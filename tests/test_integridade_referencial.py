"""Integridade SQLite e operações de estoque em bancos temporários protegidos."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import sqlite3
import subprocess
import sys
from threading import Barrier
import unittest
from unittest.mock import patch

from database import caminho_banco, conectar, criar_tabelas, validar_banco
from isolamento_sqlite import ambiente_sqlite_temporario, iniciar_app_teste


class IntegridadeTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(ambiente_sqlite_temporario())
        criar_tabelas()

    def test_cada_conexao_recusa_movimentacao_sem_produto(self):
        for _ in range(2):
            with closing(conectar()) as conn:
                self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone(), (1,))
                with self.assertRaises(sqlite3.IntegrityError) as erro, conn:
                    conn.execute("""INSERT INTO movimentacoes(produto_id,tipo,quantidade,data)
                                    VALUES ('ausente','entrada',1,'2026-01-01')""")
                self.assertEqual(erro.exception.sqlite_errorcode, sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY)

    def test_pedidos_vendas_e_notificacoes_exigem_registro_pai(self):
        comandos = [
            "INSERT INTO pedido_itens VALUES (9,'a','Pastilha',1,3500)",
            "INSERT INTO vendas(pedido_id,origem,cliente,criado_em,criado_por) VALUES (9,'pedido','x','2026','y')",
            "INSERT INTO venda_itens VALUES (9,'a','Pastilha',1,3500,NULL)",
            "INSERT INTO assistente_confirmacoes VALUES ('t',9)",
            "INSERT INTO notificacoes_pedido VALUES (9)",
            "INSERT OR IGNORE INTO notificacoes_lidas VALUES ('x',9,'2026')",
        ]
        with closing(conectar()) as conn:
            for sql in comandos:
                with self.subTest(sql=sql):
                    with self.assertRaises(sqlite3.IntegrityError) as erro, conn:
                        conn.execute(sql)
                    self.assertEqual(erro.exception.sqlite_errorcode, sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY)

    def test_todas_as_aberturas_falham_e_fecham_se_sqlite_ignorar_ativacao(self):
        abrir = sqlite3.connect
        abertas = []

        def em_transacao(*args, **kwargs):
            conn = abrir(*args, **kwargs)
            abertas.append(conn)
            conn.execute('PRAGMA foreign_keys = OFF')
            conn.execute('BEGIN')  # O SQLite passa a ignorar a ativação.
            return conn

        with patch.object(sqlite3, 'connect', em_transacao):
            for operacao in (conectar, validar_banco, criar_tabelas):
                with self.subTest(operacao=operacao.__name__):
                    if operacao == criar_tabelas:
                        # Exercitar a abertura de criação sem a leitura de um banco existente.
                        os.environ['MOTOERP_DB'] = str(caminho_banco().with_name('novo.db'))
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'ativar as chaves'):
                        operacao()
                    with self.assertRaises(sqlite3.ProgrammingError):
                        abertas[-1].execute('SELECT 1')

    def test_validacao_respeita_bloqueio_exclusivo_sem_arquivo_journal(self):
        with closing(conectar()) as escritor, escritor:
            escritor.execute('BEGIN EXCLUSIVE')
            with self.assertRaises(sqlite3.OperationalError) as erro:
                validar_banco(exigir_usuarios=False)
            self.assertEqual(erro.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        validar_banco(exigir_usuarios=False)

    def test_validacao_nao_libera_bloqueio_de_outro_escritor_do_processo(self):
        with closing(conectar()) as escritor, escritor:
            escritor.execute('BEGIN IMMEDIATE')
            validar_banco(exigir_usuarios=False)
            resultado = subprocess.run([sys.executable, '-B', '-c', '''
from contextlib import closing
import sqlite3
from database import conectar
with closing(conectar()) as conn:
    conn.execute('PRAGMA busy_timeout=0')
    try:
        conn.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as erro:
        if erro.sqlite_errorcode == sqlite3.SQLITE_BUSY:
            raise SystemExit(0)
        raise
    raise SystemExit(1)
'''], capture_output=True, text=True, timeout=15)
            self.assertEqual(resultado.returncode, 0, resultado.stderr)

    def test_banco_wal_fechado_nao_ganha_auxiliares_na_validacao(self):
        with closing(conectar()) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
        banco = caminho_banco()
        antes = set(banco.parent.iterdir())
        self.assertFalse(banco.with_name(banco.name + '-wal').exists())
        with self.assertRaisesRegex(sqlite3.OperationalError, 'WAL'):
            validar_banco(exigir_usuarios=False)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'WAL'):
            criar_tabelas()
        self.assertEqual(set(banco.parent.iterdir()), antes)

    def test_troca_para_wal_entre_conferencia_e_abertura_impede_validacao(self):
        banco = caminho_banco()
        antes = set(banco.parent.iterdir())
        abrir = sqlite3.connect

        def trocar_modo(*args, **kwargs):
            with closing(abrir(banco)) as escritor:
                self.assertEqual(escritor.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            return abrir(*args, **kwargs)

        with patch.object(sqlite3, 'connect', trocar_modo):
            with self.assertRaises(sqlite3.OperationalError):
                validar_banco(exigir_usuarios=False)
        self.assertEqual(set(banco.parent.iterdir()), antes)

    def test_troca_para_wal_apos_leitura_impede_migracao(self):
        banco = caminho_banco()
        with closing(conectar()) as conn:
            conn.execute('DROP INDEX idx_vendas_data')
        abrir = sqlite3.connect

        def trocar_antes_da_escrita(destino, **kwargs):
            if destino == banco:
                with closing(abrir(banco)) as escritor:
                    self.assertEqual(escritor.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            return abrir(destino, **kwargs)

        with patch.object(sqlite3, 'connect', trocar_antes_da_escrita):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'WAL'):
                criar_tabelas(com_usuarios=True)
        with closing(conectar()) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_schema WHERE name='idx_vendas_data'").fetchone())
            self.assertIsNone(conn.execute('SELECT 1 FROM usuarios').fetchone())

    def test_colunas_corretas_sem_fk_ou_com_cascata_impedem_inicio_e_preparacao(self):
        for definicao in ('', 'REFERENCES pedidos(id) ON DELETE CASCADE'):
            with self.subTest(definicao=definicao):
                with closing(conectar()) as conn, conn:
                    conn.execute('DROP TABLE assistente_confirmacoes')
                    conn.execute(f'''CREATE TABLE assistente_confirmacoes (
                        token TEXT PRIMARY KEY, pedido_id INTEGER NOT NULL {definicao})''')
                antes = caminho_banco().read_bytes()
                with self.assertRaisesRegex(ValueError, 'assistente_confirmacoes'):
                    validar_banco(exigir_usuarios=False)
                with self.assertRaisesRegex(ValueError, 'assistente_confirmacoes'):
                    criar_tabelas(com_usuarios=True)
                self.assertEqual(caminho_banco().read_bytes(), antes)

    def test_tabela_adicional_com_cascata_impede_inicio(self):
        with closing(conectar()) as conn, conn:
            conn.execute('''CREATE TABLE legado (
                produto_id TEXT REFERENCES produtos(id) ON DELETE CASCADE)''')
        with self.assertRaisesRegex(ValueError, 'legado'):
            validar_banco(exigir_usuarios=False)
        with closing(conectar()) as conn:
            conn.execute('ALTER TABLE produtos DROP COLUMN categoria')
        with self.assertRaisesRegex(ValueError, 'legado'):
            validar_banco(exigir_usuarios=False)
        with self.assertRaisesRegex(ValueError, 'legado'):
            criar_tabelas()


class EstoqueTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(ambiente_sqlite_temporario())
        criar_tabelas()
        self.db = self.enterContext(closing(conectar()))
        with self.db:
            self.db.execute("INSERT INTO produtos(id,nome,preco,quantidade) VALUES ('a','Pastilha',35,1)")
        self.app = iniciar_app_teste()
        self.client = self.administrador()

    def administrador(self):
        client = self.app.test_client()
        with client.session_transaction() as sessao:
            sessao.update(user='teste', tipo='admin', csrf='estoque', pedido_csrf='estoque',
                          instancia_login=self.app.config['INSTANCIA_LOGIN'])
        return client

    def enviar(self, rota, **dados):
        resposta = self.client.post(rota, data=dict(csrf='estoque', **dados), follow_redirects=True)
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_data(as_text=True)

    def test_produto_zerado_com_movimentacao_preserva_historico(self):
        self.enviar('/movimentar', produto_id='a', tipo='saida', quantidade='1')
        pagina = self.enviar('/delete_produto/a')
        self.assertIn('movimentações registradas', pagina)
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos').fetchall(), [(0,)])
        self.assertEqual(self.db.execute('SELECT produto_id, tipo FROM movimentacoes').fetchall(), [('a', 'saida')])
        self.assertIn('Pastilha', self.client.get('/historico').get_data(as_text=True))

    def test_reservas_bloqueiam_exclusao_ate_cancelamento_sem_perder_pedido(self):
        self.enviar('/pedidos', acao='criar', cliente='Teste', produto_id='a', quantidade='1')
        for status in ('reservado', 'separando', 'pronto'):
            if status != 'reservado':
                self.enviar('/pedidos', acao=status, pedido_id=1)
            self.assertEqual(self.db.execute('SELECT status FROM pedidos').fetchone(), (status,))
            self.assertIn('reservas ativas', self.enviar('/delete_produto/a'))
        self.enviar('/pedidos', acao='cancelado', pedido_id=1)
        self.assertIn('Produto excluído.', self.enviar('/delete_produto/a'))
        self.assertEqual(self.db.execute('SELECT id FROM produtos').fetchall(), [])
        self.assertEqual(self.db.execute('SELECT nome FROM pedido_itens').fetchall(), [('Pastilha',)])
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_finalizar_preserva_venda_e_bloqueia_exclusao_pelo_historico(self):
        self.enviar('/pedidos', acao='criar', cliente='Teste', produto_id='a', quantidade='1')
        for status in ('separando', 'pronto', 'finalizado'):
            self.enviar('/pedidos', acao=status, pedido_id=1)
        self.assertIn('movimentações registradas', self.enviar('/delete_produto/a'))
        self.assertEqual(self.db.execute('SELECT pedido_id FROM vendas').fetchall(), [(1,)])
        self.assertEqual(self.db.execute('SELECT nome, preco_centavos FROM venda_itens').fetchall(),
                         [('Pastilha', 3500)])
        self.assertEqual(self.db.execute('SELECT quantidade FROM movimentacoes').fetchall(), [(1,)])

    def test_exclusao_concorrente_com_saida_nunca_deixa_movimentacao_orfa(self):
        barreira = Barrier(2, timeout=10)

        def enviar(rota):
            client = self.administrador()
            barreira.wait()
            return client.post(rota, data=dict(csrf='estoque', produto_id='a', tipo='saida', quantidade=1)).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            respostas = list(pool.map(enviar, ['/delete_produto/a', '/movimentar']))
        self.assertEqual(respostas, [302, 302])
        saldo = self.db.execute('SELECT quantidade FROM produtos').fetchall()
        saidas = self.db.execute('SELECT quantidade FROM movimentacoes').fetchall()
        self.assertIn((saldo, saidas), [([], []), ([(0,)], [(1,)])])
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_falha_na_exclusao_preserva_produto_e_libera_conexao(self):
        self.db.execute("""CREATE TRIGGER falha AFTER DELETE ON produtos
                           BEGIN SELECT RAISE(FAIL, 'falha simulada'); END""")
        self.assertIn('Não foi possível excluir', self.enviar('/delete_produto/a'))
        self.assertEqual(self.db.execute('SELECT id FROM produtos').fetchall(), [('a',)])
        self.db.execute('DROP TRIGGER falha')
        self.assertIn('Produto excluído.', self.enviar('/delete_produto/a'))

    def test_falha_apos_alterar_saldo_reverte_e_libera_nova_escrita(self):
        self.db.execute("""CREATE TRIGGER falha BEFORE INSERT ON movimentacoes
                           BEGIN SELECT RAISE(ABORT, 'erro interno de teste'); END""")
        pagina = self.enviar('/movimentar', produto_id='a', tipo='entrada', quantidade='3')
        self.assertIn('Não foi possível registrar a movimentação', pagina)
        self.assertNotIn('erro interno de teste', pagina)
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos').fetchone(), (1,))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM movimentacoes').fetchone(), (0,))
        self.db.execute('DROP TRIGGER falha')
        self.enviar('/movimentar', produto_id='a', tipo='entrada', quantidade='3')
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos').fetchone(), (4,))
        self.assertEqual(self.db.execute('SELECT quantidade FROM movimentacoes').fetchall(), [(3,)])

    def test_falha_ao_consultar_estoque_fecha_todas_as_conexoes(self):
        self.db.execute('ALTER TABLE produtos RENAME TO indisponivel')
        abrir = sqlite3.connect
        abertas = []

        def registrar(*args, **kwargs):
            conn = abrir(*args, **kwargs)
            abertas.append(conn)
            self.addCleanup(conn.close)
            return conn

        with patch.object(sqlite3, 'connect', registrar), patch.dict(self.app.config, TESTING=True):
            for rota in ('/produtos', '/movimentar', '/historico', '/relatorio_estoque'):
                with self.subTest(rota=rota):
                    abertas.clear()
                    with self.assertRaises(sqlite3.OperationalError):
                        self.client.get(rota)
                    self.assertTrue(abertas)
                    for conn in abertas:
                        with self.assertRaises(sqlite3.ProgrammingError):
                            conn.execute('SELECT 1')

    def test_falha_no_commit_por_leitor_concorrente_desfaz_saldo_e_movimentacao(self):
        abrir = sqlite3.connect
        with self.db:
            self.db.execute('BEGIN')
            self.db.execute('SELECT quantidade FROM produtos').fetchall()
            with patch.object(sqlite3, 'connect', lambda *a, **kw: abrir(*a, **kw, timeout=0)):
                pagina = self.enviar('/movimentar', produto_id='a', tipo='saida', quantidade='1')
            self.assertIn('Não foi possível registrar a movimentação', pagina)
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos').fetchall(), [(1,)])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM movimentacoes').fetchone(), (0,))
        self.enviar('/movimentar', produto_id='a', tipo='saida', quantidade='1')
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos').fetchall(), [(0,)])

    def test_falha_no_cadastro_nao_se_confunde_com_id_duplicado(self):
        dados = dict(id='b', nome='Vela', quantidade=1, preco=25, custo=10, estoque_minimo=2)
        self.db.execute("""CREATE TRIGGER falha AFTER INSERT ON produtos
                           BEGIN SELECT RAISE(FAIL, 'falha simulada'); END""")
        pagina = self.enviar('/add_produto', **dados)
        self.assertIn('Não foi possível cadastrar o produto', pagina)
        self.assertEqual(self.db.execute('SELECT id FROM produtos').fetchall(), [('a',)])
        self.db.execute('DROP TRIGGER falha')
        self.assertIn('Produto adicionado', self.enviar('/add_produto', **dados))
        self.assertIn('Já existe um produto', self.enviar('/add_produto', **dados))

    def test_falha_na_edicao_desfaz_alteracao_e_permite_nova_tentativa(self):
        dados = dict(nome='Filtro', preco=25, custo=10, estoque_minimo=2)
        self.db.execute("""CREATE TRIGGER falha AFTER UPDATE ON produtos
                           BEGIN SELECT RAISE(FAIL, 'falha simulada'); END""")
        pagina = self.enviar('/produtos/a/editar', **dados)
        self.assertIn('Não foi possível atualizar o produto', pagina)
        self.assertEqual(self.db.execute('SELECT nome FROM produtos').fetchone(), ('Pastilha',))
        self.db.execute('DROP TRIGGER falha')
        self.assertIn('Filtro atualizado', self.enviar('/produtos/a/editar', **dados))
