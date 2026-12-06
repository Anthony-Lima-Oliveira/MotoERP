"""Executor de testes com SQLite limitado a um diretório temporário privado."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


RAIZ_PROJETO = Path(__file__).resolve().parents[1]
CODIGO_BANCO_INSEGURO = 86


def interromper(motivo):
    print(f"SQLite de teste bloqueado: {motivo}", file=sys.stderr, flush=True)
    # A violação deve parar também um runner que capture exceções ou uma thread HTTP.
    os._exit(CODIGO_BANCO_INSEGURO)


@contextmanager
def proteger_sqlite(pasta):
    pasta = Path(pasta).resolve(strict=True)
    conectar_original = sqlite3.connect

    def caminho_permitido(nome):
        caminho = Path(nome).resolve()
        if not caminho.is_relative_to(pasta):
            interromper(f"arquivo fora do diretório temporário: {caminho}")
        if caminho.exists() and caminho.stat().st_nlink != 1:
            interromper(f"arquivo com outro vínculo no sistema de arquivos: {caminho}")
        return caminho

    def conectar(database, *args, **kwargs):
        nome = os.fsdecode(database)
        if not nome or nome.startswith('file:'):
            interromper("use um caminho simples no diretório temporário ou :memory:")
        em_memoria = nome == ':memory:'
        origem = nome if em_memoria else caminho_permitido(nome)
        conexao = conectar_original(origem, *args, **kwargs)
        destinos = {schema: caminho for _, schema, caminho in conexao.execute('PRAGMA database_list')}
        principal = destinos.get('main')
        if (em_memoria and principal != '') or (
            not em_memoria and (not principal or caminho_permitido(principal) != origem)
        ):
            interromper(f"PRAGMA database_list retornou um banco principal inesperado: {principal!r}")
        for caminho in destinos.values():
            if caminho:
                caminho_permitido(caminho)
        # As conexões verificadas não podem anexar outro arquivo posteriormente.
        conexao.set_authorizer(lambda acao, *_: sqlite3.SQLITE_DENY if acao == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK)
        return conexao

    with patch.object(sqlite3, 'connect', conectar), patch.object(sqlite3.dbapi2, 'connect', conectar):
        yield


@contextmanager
def ambiente_sqlite_temporario():
    cwd_original = Path.cwd()
    with tempfile.TemporaryDirectory(prefix='motoerp-testes-isolados-') as nome:
        pasta = Path(nome).resolve()
        # Os processos de teste de reinício também importam app.py e herdam o bloqueio.
        (pasta / 'sitecustomize.py').write_text(
            'import os\n'
            'try:\n'
            '    from isolamento_sqlite import proteger_sqlite\n'
            '    protecao = proteger_sqlite(os.environ["MOTOERP_SQLITE_TEST_ROOT"])\n'
            '    protecao.__enter__()\n'
            'except BaseException as erro:\n'
            '    print(f"Falha na proteção SQLite do subprocesso: {erro}", flush=True)\n'
            f'    os._exit({CODIGO_BANCO_INSEGURO})\n',
            encoding='utf-8',
        )
        ambiente = {
            'MOTOERP_SQLITE_TEST_ROOT': str(pasta),
            'MOTOERP_SECRET_KEY': 'chave-do-ambiente-isolado-de-testes',
            'PYTHONPATH': os.pathsep.join((str(pasta), str(Path(__file__).resolve().parent), str(RAIZ_PROJETO))),
            'PYTHONDONTWRITEBYTECODE': '1',
            'TEMP': str(pasta),
            'TMP': str(pasta),
            'TMPDIR': str(pasta),
        }
        with patch.dict(os.environ, ambiente), patch.object(tempfile, 'tempdir', str(pasta)), proteger_sqlite(pasta):
            os.chdir(pasta)
            try:
                yield pasta
            finally:
                os.chdir(cwd_original)


def confirmar_banco_isolado():
    """Exibe o caminho efetivo do conector da aplicação antes de importar app.py."""
    from database import conectar

    with closing(conectar()) as conexao:
        destinos = conexao.execute('PRAGMA database_list').fetchall()
    principal = next(caminho for _, schema, caminho in destinos if schema == 'main')
    print(f'PRAGMA database_list (main): {principal}', flush=True)
    return Path(principal).resolve()


if __name__ == '__main__':
    sys.path.insert(0, str(RAIZ_PROJETO))
    with ambiente_sqlite_temporario():
        confirmar_banco_isolado()
        suite = unittest.defaultTestLoader.discover(str(RAIZ_PROJETO / 'tests'))
        resultado = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(not resultado.wasSuccessful())
