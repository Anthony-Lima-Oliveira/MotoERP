"""Homologação com dois processos reais e SQLite em uma instalação descartável."""
import hmac
from http.client import HTTPConnection
import json
import os
import shutil
import subprocess
import sys
from threading import Timer
import unittest

from isolamento_sqlite import RAIZ_PROJETO, ambiente_sqlite_temporario


WEBHOOK = '/webhooks/whatsapp'
DESAFIO = '?hub.mode=subscribe&hub.verify_token=teste-verificacao&hub.challenge=0042'
SERVIDOR = """
import sys, threading
from homologacao import criar_servidor
servidor = criar_servidor(sys.argv[1], porta=0)
print(*servidor.socket.getsockname(), flush=True)
threading.Thread(target=servidor.run, daemon=True).start()
sys.stdin.read()
servidor.task_dispatcher.shutdown()
servidor.close()
"""


def requisicao(porta, metodo, rota, corpo=None, headers=None):
    cliente = HTTPConnection('127.0.0.1', porta, timeout=5)
    try:
        cliente.request(metodo, rota, corpo, headers or {})
        resposta = cliente.getresponse()
        return resposta.status, resposta.read().decode(), resposta.headers
    finally:
        cliente.close()


def assinar(corpo):
    assinatura = 'sha256=' + hmac.digest(b'teste-assinatura', corpo, 'sha256').hex()
    return {'Content-Type': 'application/json', 'X-Hub-Signature-256': assinatura}


def encerrar(processo):
    try:
        processo.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        processo.kill()
        processo.communicate()
        raise


class HomologacaoTest(unittest.TestCase):
    def setUp(self):
        pasta = self.enterContext(ambiente_sqlite_temporario())
        self.projeto = pasta / 'MotoERP'
        self.projeto.mkdir()
        shutil.copyfile(RAIZ_PROJETO / 'homologacao.py', self.projeto / 'homologacao.py')
        dados = pasta / 'MotoERP-Homologacao' / 'dados'
        dados.mkdir(parents=True)
        self.banco = dados / 'whatsapp_homologacao.db'
        self.ambiente = dict(os.environ, MOTOERP_DB=str(self.banco), MOTOERP_SQLITE_TEST_ROOT=str(dados),
                             MOTOERP_SENHA_TESTE='teste-operador-local', WHATSAPP_OPERADOR='operador',
                             WHATSAPP_VERIFY_TOKEN='teste-verificacao', WHATSAPP_APP_SECRET='teste-assinatura',
                             WHATSAPP_WABA_ID='teste-conta', WHATSAPP_PHONE_NUMBER_ID='teste-numero')

    def executar(self, *args, ambiente=None):
        return subprocess.run([sys.executable, '-B', 'homologacao.py', *args], cwd=self.projeto,
                              env=ambiente or self.ambiente, capture_output=True, text=True, timeout=10)

    def iniciar(self, servico):
        processo = subprocess.Popen([sys.executable, '-B', '-c', SERVIDOR, servico], cwd=self.projeto,
                                    env=self.ambiente, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
        self.addCleanup(encerrar, processo)
        limite = Timer(15, processo.kill)
        limite.start()
        try:
            endereco = processo.stdout.readline().split()
        finally:
            limite.cancel()
        if not endereco:
            self.fail(processo.stderr.read())
        host, porta = endereco
        self.assertEqual(host, '127.0.0.1')
        return int(porta)

    def entrar(self, central, senha='teste-operador-local'):
        status, _, headers = requisicao(central, 'POST', '/', f'usuario=operador&senha={senha}',
                                        {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual((status, headers['Location']), (302, '/home'))
        return {'Cookie': headers['Set-Cookie'].split(';')[0]}

    def test_central_privada_exige_login_e_nao_compartilha_cookie_com_erp(self):
        self.assertEqual(self.executar('preparar').returncode, 0)
        central = self.iniciar('central')
        self.assertEqual(requisicao(central, 'GET', '/atendimento')[0], 302)
        self.assertTrue(self.entrar(central)['Cookie'].startswith('motoerp_homologacao='))
        self.assertEqual(requisicao(central, 'POST', '/webhooks/whatsapp')[0], 503)

    def test_troca_de_senha_exige_operador_existente_e_outra_senha_ficticia(self):
        self.assertEqual(self.executar('preparar').returncode, 0)
        invalida = self.ambiente | {'MOTOERP_SENHA_TESTE': 'sem-prefixo'}
        self.assertNotEqual(self.executar('senha', ambiente=invalida).returncode, 0)
        outra = self.ambiente | {'MOTOERP_SENHA_TESTE': 'teste-temporaria'}
        self.assertNotEqual(self.executar('senha', ambiente=outra | {'WHATSAPP_OPERADOR': 'ausente'}).returncode, 0)
        resultado = self.executar('senha', ambiente=outra)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertNotIn('teste-temporaria', resultado.stdout + resultado.stderr)
        self.entrar(self.iniciar('central'), 'teste-temporaria')

    def test_textos_assinados_aparecem_uma_vez_na_central_autenticada(self):
        self.assertEqual(self.executar('preparar').returncode, 0)
        central = self.iniciar('central')
        receptor = self.iniciar('receptor')
        cookie = self.entrar(central)
        mensagens = [
            {'id': 'wamid.local.1', 'from': '5500000000000', 'from_user_id': 'BR.TESTE',
             'type': 'text', 'text': {'body': 'Olá, tem relação para CG 160?'}},
            {'id': 'wamid.local.2', 'from_user_id': 'BR.TESTE',
             'type': 'text', 'text': {'body': 'Preço <unitário> & prazo'}},
        ]
        valor = {'metadata': {'phone_number_id': 'teste-numero'}, 'messages': mensagens}
        entrada = {'id': 'teste-conta', 'changes': [{'field': 'messages', 'value': valor}]}
        corpo = json.dumps({'object': 'whatsapp_business_account', 'entry': [entrada]}, ensure_ascii=False).encode()
        headers = assinar(corpo)
        self.assertEqual(requisicao(receptor, 'POST', WEBHOOK, corpo + b' ', headers)[0], 403)
        self.assertNotIn('CG 160', requisicao(central, 'GET', '/atendimento', headers=cookie)[1])
        for _ in range(2):
            self.assertEqual(requisicao(receptor, 'POST', WEBHOOK, corpo, headers)[:2], (200, ''))
        status, html, _ = requisicao(central, 'GET', '/atendimento', headers=cookie)
        self.assertEqual(status, 200)
        self.assertIn('WhatsApp oficial', html)
        self.assertIn('Somente leitura', html)
        self.assertEqual(html.count('<p>Olá, tem relação para CG 160?</p>'), 1)
        self.assertEqual(html.count('<p>Preço &lt;unitário&gt; &amp; prazo</p>'), 1)
        for oculto in ('5500000000000', 'BR.TESTE', 'Enviar resposta', 'Assumir atendimento', 'Devolver à IA'):
            self.assertNotIn(oculto, html)

    def test_receptor_aceita_apenas_get_e_post_no_caminho_literal(self):
        self.assertEqual(self.executar('preparar').returncode, 0)
        receptor = self.iniciar('receptor')
        self.assertEqual(requisicao(receptor, 'GET', WEBHOOK + DESAFIO)[:2], (200, '0042'))
        self.assertEqual(requisicao(receptor, 'GET', WEBHOOK)[0], 403)
        self.assertEqual(requisicao(receptor, 'POST', WEBHOOK)[0], 403)
        for metodo in ('HEAD', 'OPTIONS', 'PUT', 'PATCH', 'DELETE', 'TRACE', 'CONNECT'):
            with self.subTest(metodo=metodo):
                status, _, headers = requisicao(receptor, metodo, WEBHOOK + DESAFIO)
                self.assertEqual((status, headers['Allow']), (405, 'GET, POST'))
        for rota in ('/', '/atendimento', '/assistente', '/home', '/produtos', '/api/notificacoes',
                     '/static/logo.png', WEBHOOK + '/', WEBHOOK + '/extra', WEBHOOK.upper(), '/' + WEBHOOK,
                     '/webhooks//whatsapp', '/webhooks%2Fwhatsapp', '/webhooks/%77hatsapp',
                     '/a/../webhooks/whatsapp', 'http://localhost' + WEBHOOK):
            for metodo in ('GET', 'POST'):
                with self.subTest(rota=rota, metodo=metodo):
                    self.assertEqual(requisicao(receptor, metodo, rota + DESAFIO)[:2], (404, ''))

    def test_waitress_recusa_corpo_acima_de_tres_mib_antes_de_receber_o_conteudo(self):
        self.assertEqual(self.executar('preparar').returncode, 0)
        receptor = self.iniciar('receptor')
        limite = 3 * 1024 * 1024
        corpo = b'{"object":"whatsapp_business_account","entry":[]}'.ljust(limite)
        self.assertEqual(requisicao(receptor, 'POST', WEBHOOK, corpo, assinar(corpo))[0], 200)
        self.assertEqual(requisicao(receptor, 'POST', WEBHOOK, headers={'Content-Length': str(limite + 1)})[0], 413)

    def test_preparar_cria_apenas_banco_externo_novo(self):
        resultado = self.executar('preparar')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertTrue(self.banco.is_file())
        self.assertFalse((self.projeto / 'erp.db').exists())
        self.assertNotIn('teste-operador-local', resultado.stdout + resultado.stderr)
        anterior = self.banco.read_bytes()
        self.assertNotEqual(self.executar('preparar').returncode, 0)
        self.assertEqual(self.banco.read_bytes(), anterior)

    def test_banco_ausente_nao_sugere_preparar_erp_original(self):
        resultado = self.executar('central')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('homologacao.py preparar', resultado.stderr)
        self.assertNotIn('app.py --preparar-banco', resultado.stderr)
        self.assertFalse(self.banco.exists())

    def test_preparar_preserva_arquivos_auxiliares_preexistentes(self):
        auxiliar = self.banco.with_name(self.banco.name + '-journal')
        auxiliar.write_bytes(b'pendente')
        resultado = self.executar('preparar')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertEqual(auxiliar.read_bytes(), b'pendente')
        self.assertFalse(self.banco.exists())

    def test_falha_ao_abrir_para_cadastro_permite_repetir_preparacao(self):
        falha = """
import sys, runpy
def indisponivel(evento, args):
    if evento == 'sqlite3.connect' and str(args[0]).endswith('?mode=rw'):
        raise OSError('falha simulada de abertura')
sys.addaudithook(indisponivel)
runpy.run_path('homologacao.py', run_name='__main__')
"""
        resultado = subprocess.run([sys.executable, '-B', '-c', falha, 'preparar'], cwd=self.projeto,
                                   env=self.ambiente, capture_output=True, text=True, timeout=10)
        self.assertIn('falha simulada de abertura', resultado.stderr)
        self.assertFalse(self.banco.exists())
        self.assertEqual(self.executar('preparar').returncode, 0)

    def test_servidores_recusam_operador_ausente_e_receptor_exige_credenciais_ficticias(self):
        self.assertEqual(self.executar('preparar').returncode, 0)
        for servico, campo, valor in (('central', 'WHATSAPP_OPERADOR', 'ausente'),
                                      ('receptor', 'WHATSAPP_OPERADOR', 'ausente'),
                                      ('receptor', 'WHATSAPP_VERIFY_TOKEN', ''),
                                      ('receptor', 'WHATSAPP_APP_SECRET', 'sem-prefixo'),
                                      ('receptor', 'WHATSAPP_WABA_ID', '123'),
                                      ('receptor', 'WHATSAPP_PHONE_NUMBER_ID', '123')):
            with self.subTest(servico=servico, campo=campo):
                resultado = subprocess.run([sys.executable, '-B', '-c', SERVIDOR, servico],
                                           cwd=self.projeto, env=self.ambiente | {campo: valor},
                                           input='', capture_output=True, text=True, timeout=10)
                self.assertNotEqual(resultado.returncode, 0)
                self.assertIn(campo, resultado.stderr)
                self.assertNotIn('sem-prefixo', resultado.stderr)
                self.assertEqual(resultado.stdout, '')

    def test_recusa_configuracao_incompleta_ou_redirecionada_antes_de_criar(self):
        for alteracao in (
            {'MOTOERP_DB': ''},
            {'MOTOERP_DB': str(self.projeto / 'erp.db')},
            {'MOTOERP_SQLITE_TEST_ROOT': str(self.banco.parent.parent)},
            {'MOTOERP_SENHA_TESTE': 'sem-marca-de-teste'},
            {'WHATSAPP_OPERADOR': ''},
        ):
            with self.subTest(campos=list(alteracao)):
                resultado = self.executar('preparar', ambiente=self.ambiente | alteracao)
                self.assertIn('Homologação interrompida', resultado.stderr)
                self.assertFalse(self.banco.exists())
                self.assertFalse((self.projeto / 'erp.db').exists())
