"""Homologação local do WhatsApp com dados exclusivamente sintéticos."""
from argparse import ArgumentParser
from contextlib import closing
import os
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory

from waitress import create_server
from werkzeug.wrappers import Response

import database
import seguranca


DADOS = Path(__file__).resolve().parent.parent / 'MotoERP-Homologacao' / 'dados'
BANCO = DADOS / 'whatsapp_homologacao.db'
WEBHOOK = '/webhooks/whatsapp'
PORTAS = {'central': 8090, 'receptor': 8091}


def validar_destino_e_operador():
    raiz = Path(os.environ.get('MOTOERP_SQLITE_TEST_ROOT', ''))
    if raiz != DADOS or not os.environ.get('MOTOERP_DB') or database.caminho_banco() != BANCO:
        raise ValueError('Banco fora da homologação.')
    if any(os.path.lexists(str(BANCO) + sufixo) for sufixo in ('-journal', '-wal', '-shm')):
        raise ValueError('Arquivo auxiliar do SQLite encontrado. Verifique a homologação.')
    operador = os.environ.get('WHATSAPP_OPERADOR', '').strip()
    if not 1 <= len(operador) <= 40:
        raise ValueError('Informe WHATSAPP_OPERADOR.')
    return operador


def exigir_operador(conn, operador):
    if not conn.execute("SELECT 1 FROM usuarios WHERE usuario=? AND tipo='operador'", (operador,)).fetchone():
        raise ValueError('WHATSAPP_OPERADOR ausente no banco de homologação.')


def senha_ficticia():
    senha = os.environ.pop('MOTOERP_SENHA_TESTE', '')
    if not senha.startswith('teste-'):
        raise ValueError('Use uma senha fictícia com prefixo teste-.')
    seguranca.validar_senha(senha)
    return senha


def preparar():
    operador = validar_destino_e_operador()
    senha = senha_ficticia()
    if os.path.lexists(BANCO):
        raise ValueError('Banco de homologação já existente.')
    with TemporaryDirectory(dir=DADOS) as pasta:
        novo = Path(pasta) / BANCO.name
        os.environ['MOTOERP_DB'] = str(novo)
        try:
            database.criar_tabelas()
            with closing(database.conectar()) as conn:
                seguranca.salvar_usuario(conn, operador, senha, 'operador')
            database.validar_banco()
        finally:
            os.environ['MOTOERP_DB'] = str(BANCO)
        # Só publique o banco completo, sem substituir um destino criado em paralelo.
        os.link(novo, BANCO)


def trocar_senha():
    operador = validar_destino_e_operador()
    senha = senha_ficticia()
    with closing(database.conectar(database.validar_banco())) as conn:
        conn.execute('BEGIN IMMEDIATE')
        exigir_operador(conn, operador)
        seguranca.salvar_usuario(conn, operador, senha, 'operador')


def somente_webhook(aplicacao):
    def receber(environ, start_response):
        # Waitress decodifica PATH_INFO e remove barras iniciais repetidas.
        original = environ.get('REQUEST_URI', '').partition('?')[0]
        if original != WEBHOOK or environ.get('PATH_INFO') != WEBHOOK:
            return Response(status=404)(environ, start_response)
        if environ.get('REQUEST_METHOD') not in ('GET', 'POST'):
            return Response(status=405, headers={'Allow': 'GET, POST'})(environ, start_response)
        environ.pop('HTTP_COOKIE', None)
        return aplicacao(environ, start_response)

    return receber


def criar_servidor(servico, porta=None):
    from app import inicializar

    padrao = PORTAS[servico]
    operador = validar_destino_e_operador()
    os.environ.pop('MOTOERP_SENHA_TESTE', None)
    if servico == 'central':
        for nome in list(os.environ):
            if nome.startswith('WHATSAPP_'):
                os.environ.pop(nome)
    else:
        for campo in ('WHATSAPP_VERIFY_TOKEN', 'WHATSAPP_APP_SECRET', 'WHATSAPP_WABA_ID',
                      'WHATSAPP_PHONE_NUMBER_ID'):
            if not os.environ.get(campo, '').startswith('teste-'):
                raise ValueError(f'{campo} deve ser fictício e começar com teste-.')
    # A inicialização operacional pode vincular pendências. Confira o destinatário antes.
    with closing(database.conectar(database.validar_banco())) as conn:
        exigir_operador(conn, operador)
    os.environ['MOTOERP_SECRET_KEY'] = secrets.token_hex(32)
    aplicacao = inicializar()
    aplicacao.config.update(DEBUG=False, SESSION_COOKIE_NAME='motoerp_homologacao')
    opcoes = {}
    if servico == 'receptor':
        aplicacao = somente_webhook(aplicacao)
        # Waitress 3.0.2 rejeita tamanhos >= ao limite. O webhook aceita até 3 MiB inclusive.
        opcoes['max_request_body_size'] = 3 * 1024 * 1024 + 1
    return create_server(aplicacao, host='127.0.0.1', port=padrao if porta is None else porta, **opcoes)


def main():
    parser = ArgumentParser(allow_abbrev=False)
    parser.add_argument('acao', choices=('preparar', 'senha', *PORTAS))
    acao = parser.parse_args().acao
    if acao == 'preparar':
        return preparar()
    if acao == 'senha':
        return trocar_senha()
    servidor = criar_servidor(acao)
    print(f'{acao} em http://127.0.0.1:{servidor.effective_port}', flush=True)
    servidor.run()


if __name__ == '__main__':
    try:
        main()
    except database.BancoNaoPreparado:
        raise SystemExit('Banco de homologação ausente ou incompatível. Preserve qualquer banco existente. '
                         'Para um banco novo, execute homologacao.py preparar no ambiente virtual.') from None
    except (ValueError, OSError, sqlite3.Error) as erro:
        raise SystemExit(f'Homologação interrompida. {erro}') from None
