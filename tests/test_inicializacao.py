"""Contratos de importação e inicialização, sempre em uma instalação descartável."""
from contextlib import closing
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest

from isolamento_sqlite import ambiente_sqlite_temporario, CODIGO_BANCO_INSEGURO, RAIZ_PROJETO


class InicializacaoTest(unittest.TestCase):
    def setUp(self):
        self.pasta = self.enterContext(ambiente_sqlite_temporario())
        self.projeto = self.pasta / 'instalação teste'
        self.projeto.mkdir()
        for nome in ('app.py', 'database.py', 'seguranca.py', 'gerenciar_usuarios.py'):
            shutil.copyfile(RAIZ_PROJETO / nome, self.projeto / nome)
        self.ambiente = os.environ.copy()
        self.ambiente.pop('MOTOERP_SECRET_KEY', None)
        self.ambiente.pop('MOTOERP_DB', None)
        self.banco = self.projeto / 'erp.db'

    def executar(self, *args, cwd=None):
        return subprocess.run([sys.executable, '-B', *args], cwd=cwd or self.projeto,
                              env=self.ambiente, capture_output=True, text=True, timeout=20)

    def iniciar(self, *args):
        # Exercita o ponto de entrada sem escutar em uma porta.
        return self.executar('-c', '''
from unittest.mock import patch
import runpy
with patch('flask.Flask.run', lambda *a, **kw: print('SERVIDOR_INICIADO')):
    runpy.run_path('app.py', run_name='__main__')
''', *args)

    def test_importar_nao_conecta_nem_cria_arquivos(self):
        antes = set(self.pasta.rglob('*'))
        resultado = self.executar('-c', '''
import sys
def auditar(evento, args):
    if evento == 'sqlite3.connect':
        raise AssertionError('Conexão SQLite durante a importação')
sys.addaudithook(auditar)
import app
''')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(set(self.pasta.rglob('*')), antes)

    def test_banco_padrao_independe_do_diretorio_de_execucao(self):
        codigo = '''
import sys
sys.path.insert(0, sys.argv[1])
from database import criar_tabelas
criar_tabelas()
'''
        resultado = self.executar('-c', codigo, str(self.projeto), cwd=self.pasta)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertTrue((self.projeto / 'erp.db').is_file())
        self.assertFalse((self.pasta / 'erp.db').exists())

    def test_banco_ausente_interrompe_antes_de_criar_banco_ou_chave(self):
        antes = set(self.pasta.rglob('*'))
        resultado = self.iniciar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('py app.py --preparar-banco', resultado.stderr)
        self.assertNotIn('SERVIDOR_INICIADO', resultado.stdout)
        self.assertEqual(set(self.pasta.rglob('*')), antes)

    def test_wsgi_nao_atende_sem_inicializacao_operacional(self):
        resultado = self.executar('-c', '''
from app import app
resposta = app.test_client().get('/')
assert resposta.status_code == 503
assert 'py app.py' in resposta.get_data(as_text=True)
''')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(self.banco.exists())

    def test_operacao_mantem_o_destino_validado(self):
        self.preparar()
        resultado = self.executar('-c', '''
import os
from pathlib import Path
import app
app.inicializar()
os.environ['MOTOERP_DB'] = str(Path('outro.db').resolve())
with app.conectar() as conn:
    caminho = conn.execute('PRAGMA database_list').fetchone()[2]
    assert Path(caminho).resolve() == Path('erp.db').resolve()
''')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse((self.projeto / 'outro.db').exists())

    def test_gerenciar_usuarios_nao_prepara_banco_implicitamente(self):
        resultado = self.executar('gerenciar_usuarios.py', 'listar')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('py app.py --preparar-banco', resultado.stderr)
        self.assertFalse(self.banco.exists())

    def test_conexao_operacional_nao_cria_banco_ausente(self):
        resultado = self.executar('-c', '''
import sqlite3
from database import conectar
try:
    conectar().close()
except sqlite3.OperationalError:
    pass
''')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(self.banco.exists())

    def preparar(self):
        resultado = self.iniciar('--preparar-banco')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertNotIn('SERVIDOR_INICIADO', resultado.stdout)
        self.assertIn('Banco preparado', resultado.stdout)

    def test_preparacao_explicita_e_inicio_operacional(self):
        self.preparar()
        self.assertTrue(self.banco.is_file())
        with closing(sqlite3.connect(self.banco)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM usuarios').fetchone()[0], 2)
        self.assertFalse((self.projeto / 'secret_key.txt').exists())
        antes = self.banco.read_bytes()
        self.preparar()
        resultado = self.iniciar()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('SERVIDOR_INICIADO', resultado.stdout)
        self.assertEqual(self.banco.read_bytes(), antes)
        self.assertTrue((self.projeto / 'secret_key.txt').is_file())

    def test_migracao_pendente_so_grava_com_comando_explicito(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('DROP INDEX idx_whatsapp_atendimento')
            conn.execute('ALTER TABLE whatsapp_mensagens_recebidas DROP COLUMN atendimento_id')
            conn.execute('DROP TABLE whatsapp_conversas')
            conn.execute("""INSERT INTO whatsapp_mensagens_recebidas
                (numero_id,mensagem_id,bsuid,texto) VALUES ('n','m','b','histórico')""")
        antes = self.banco.read_bytes()
        arquivos = set(self.pasta.rglob('*'))
        resultado = self.iniciar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('Migração pendente', resultado.stderr)
        self.assertIn('py app.py --preparar-banco', resultado.stderr)
        self.assertNotIn('SERVIDOR_INICIADO', resultado.stdout)
        self.assertEqual(self.banco.read_bytes(), antes)
        self.assertEqual(set(self.pasta.rglob('*')), arquivos)
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn:
            self.assertEqual(conn.execute('SELECT texto, atendimento_id FROM whatsapp_mensagens_recebidas')
                             .fetchall(), [('histórico', None)])
        self.assertEqual(self.iniciar().returncode, 0)

    def test_migracoes_previstas_preservam_movimentacao_sem_usuario(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('ALTER TABLE movimentacoes DROP COLUMN usuario')
            conn.execute('ALTER TABLE atendimentos DROP COLUMN modo')
            for coluna in ('custo', 'estoque_minimo', 'categoria'):
                conn.execute(f'ALTER TABLE produtos DROP COLUMN {coluna}')
            conn.execute("INSERT INTO produtos VALUES ('a', 'Vela', 10, 1)")
            conn.execute("INSERT INTO movimentacoes VALUES (1, 'a', 'entrada', 1, '2026-01-01')")
        antes = self.banco.read_bytes()
        resultado = self.iniciar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('py app.py --preparar-banco', resultado.stderr)
        self.assertEqual(self.banco.read_bytes(), antes)
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn:
            self.assertEqual(conn.execute('SELECT produto_id, quantidade, usuario FROM movimentacoes')
                             .fetchall(), [('a', 1, None)])
        self.assertEqual(self.iniciar().returncode, 0)

    def verificar_incompatibilidade(self, *mensagens, omitir=()):
        antes = self.banco.read_bytes()
        for args in ((), ('--preparar-banco',)):
            with self.subTest(args=args):
                resultado = self.iniciar(*args)
                self.assertNotEqual(resultado.returncode, 0)
                for mensagem in mensagens:
                    self.assertIn(mensagem, resultado.stderr)
                for texto in ('--preparar-banco', *omitir):
                    self.assertNotIn(texto, resultado.stderr)
                self.assertNotIn('SERVIDOR_INICIADO', resultado.stdout)
                self.assertNotIn('Banco preparado', resultado.stdout)
                self.assertFalse((self.projeto / 'secret_key.txt').exists())
                self.assertEqual(self.banco.read_bytes(), antes)

    def test_movimentacao_sem_produto_id_nao_recomenda_preparacao(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('ALTER TABLE produtos DROP COLUMN categoria')
            conn.execute('DROP TABLE movimentacoes')
            conn.execute('''CREATE TABLE movimentacoes (
                id INTEGER PRIMARY KEY, tipo TEXT, quantidade INTEGER, data TEXT, usuario TEXT)''')
        self.verificar_incompatibilidade('Estrutura incompatível em movimentacoes', 'produto_id')

    def test_falta_de_categoria_nao_oculta_nome_obrigatorio_do_produto(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('ALTER TABLE produtos DROP COLUMN categoria')
            conn.execute('ALTER TABLE produtos DROP COLUMN nome')
        self.verificar_incompatibilidade('Estrutura incompatível em produtos', 'nome', omitir=('categoria',))

    def test_produtos_sem_id_identifica_a_coluna_referenciada_ausente(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('DROP TABLE produtos')
            conn.execute('CREATE TABLE produtos (nome TEXT, preco REAL, quantidade INTEGER)')
        self.verificar_incompatibilidade('Estrutura incompatível em produtos', 'ausentes: id')

    def test_nome_de_coluna_migravel_ja_ocupado_impede_preparacao(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('ALTER TABLE produtos RENAME COLUMN categoria TO CATEGORIA')
        self.verificar_incompatibilidade('Estrutura incompatível em produtos', 'categoria')

    def test_falta_de_usuario_nao_oculta_fk_ausente_em_movimentacoes(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('DROP TABLE movimentacoes')
            conn.execute('''CREATE TABLE movimentacoes (
                id INTEGER PRIMARY KEY, produto_id TEXT, tipo TEXT, quantidade INTEGER, data TEXT)''')
        self.verificar_incompatibilidade('Chave estrangeira incompatível em movimentacoes')

    def test_orfao_interrompe_antes_da_chave_e_da_recuperacao_do_whatsapp(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('PRAGMA foreign_keys=OFF')
            conn.execute('DROP INDEX idx_vendas_data')
            conn.execute("INSERT INTO assistente_confirmacoes VALUES ('sintetico', 999)")
            conn.execute("""INSERT INTO whatsapp_mensagens_recebidas
                (numero_id,mensagem_id,bsuid,texto) VALUES ('n','m','b','pendente')""")
            operador = conn.execute('SELECT usuario FROM usuarios LIMIT 1').fetchone()[0]
        self.ambiente.update(WHATSAPP_PHONE_NUMBER_ID='n', WHATSAPP_OPERADOR=operador)
        self.verificar_incompatibilidade('integridade referencial', 'assistente_confirmacoes', 'pedidos',
                                         omitir=('sintetico',))

    def test_estrutura_incompativel_e_diagnosticada_antes_de_disputar_escrita(self):
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.execute('CREATE TABLE produtos (id TEXT PRIMARY KEY)')
            conn.execute('BEGIN IMMEDIATE')
            self.verificar_incompatibilidade('Estrutura incompatível em produtos', 'nome')

    def test_nome_ocupado_impede_criacao_da_tabela_ou_do_indice(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('DROP INDEX idx_vendas_data')
            conn.execute('CREATE TABLE idx_vendas_data (id INTEGER)')
            conn.execute('ALTER TABLE produtos DROP COLUMN categoria')
        self.verificar_incompatibilidade('Estrutura incompatível', 'idx_vendas_data')
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('DROP TABLE idx_vendas_data')
            conn.execute('DROP TABLE movimentacoes')
            conn.execute('CREATE VIEW movimentacoes AS SELECT id FROM produtos')
        self.verificar_incompatibilidade('Estrutura incompatível', 'movimentacoes')

    def test_nome_de_gatilho_ocupado_nao_recomenda_recriacao(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('DROP TRIGGER notificar_novo_pedido')
            conn.execute('CREATE TRIGGER NOTIFICAR_NOVO_PEDIDO AFTER INSERT ON pedidos BEGIN SELECT 1; END')
        self.verificar_incompatibilidade('Estrutura incompatível', 'notificar_novo_pedido')

    def test_falha_no_segundo_usuario_reverte_migracao_e_primeiro_usuario(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('ALTER TABLE movimentacoes DROP COLUMN usuario')
            conn.execute('DELETE FROM usuarios')
            conn.execute("""CREATE TRIGGER falha BEFORE INSERT ON usuarios
                WHEN NEW.tipo='operador' BEGIN SELECT RAISE(ABORT, 'falha simulada'); END""")
        antes = self.banco.read_bytes()
        resultado = self.iniciar('--preparar-banco')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('falha simulada', resultado.stderr)
        self.assertNotIn('PRIMEIRO ACESSO', resultado.stdout)
        self.assertEqual(self.banco.read_bytes(), antes)
        with closing(sqlite3.connect(self.banco)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM usuarios').fetchone()[0], 0)

    def test_isolamento_bloqueia_destino_externo_antes_de_abrir_sqlite(self):
        # Os dois lados ficam na instalação descartável, inclusive o destino proibido.
        externa = self.pasta / 'fora.db'
        protegida = self.pasta / 'restrita'
        protegida.mkdir()
        self.ambiente.update(MOTOERP_SQLITE_TEST_ROOT=str(protegida), MOTOERP_DB=str(externa))
        resultado = self.executar('-c', '''
from database import caminho_banco
try:
    caminho_banco()
except ValueError:
    raise SystemExit(0)
raise SystemExit(1)
''')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(externa.exists())

    def test_subprocesso_bloqueia_uris_fora_da_pasta(self):
        externa = self.pasta / 'externa.db'
        externa.touch()
        protegida = self.pasta / 'restrita'
        protegida.mkdir()
        self.ambiente['MOTOERP_SQLITE_TEST_ROOT'] = str(protegida)
        for modo in ('mode=rw', 'mode=ro', 'mode=ro&immutable=1'):
            with self.subTest(modo=modo):
                resultado = self.executar('-c', 'import sqlite3,sys; sqlite3.connect(sys.argv[1], uri=True)',
                                          externa.as_uri() + '?' + modo)
                self.assertEqual(resultado.returncode, CODIGO_BANCO_INSEGURO)

    def test_ordem_incompativel_em_insercao_posicional_impede_inicio(self):
        self.preparar()
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute('ALTER TABLE pedido_itens RENAME COLUMN quantidade TO temporaria')
            conn.execute('ALTER TABLE pedido_itens RENAME COLUMN preco_centavos TO quantidade')
            conn.execute('ALTER TABLE pedido_itens RENAME COLUMN temporaria TO preco_centavos')
        antes = self.banco.read_bytes()
        resultado = self.iniciar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('pedido_itens', resultado.stderr)
        self.assertEqual(self.banco.read_bytes(), antes)

    def test_arquivo_auxiliar_pendente_bloqueia_inicio_e_preparacao(self):
        self.preparar()
        antes = self.banco.read_bytes()
        auxiliar = self.projeto / 'erp.db-wal'
        auxiliar.write_bytes(b'pendente')
        for args in ((), ('--preparar-banco',)):
            with self.subTest(args=args):
                resultado = self.iniciar(*args)
                self.assertNotEqual(resultado.returncode, 0)
                self.assertIn('recuperação pendente', resultado.stderr)
                self.assertEqual(auxiliar.read_bytes(), b'pendente')
                self.assertEqual(self.banco.read_bytes(), antes)
