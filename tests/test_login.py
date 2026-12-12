"""Login, saída e reinício do ERP, sempre com banco e usuários temporários."""
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import flask
    TEM_FLASK = True
except ImportError:
    TEM_FLASK = False


@unittest.skipUnless(TEM_FLASK, 'Flask indisponível: testes HTTP não executados')
class LoginTest(unittest.TestCase):
    PAGINAS = (
        '/home', '/produtos', '/produtos/a/editar', '/movimentar', '/pedidos',
        '/vendas', '/atendimento', '/assistente', '/historico', '/relatorio_estoque',
    )

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self.pasta.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.pasta.name)

        ambiente = patch.dict(os.environ, {'MOTOERP_SECRET_KEY': 'teste-local-nao-usar-em-producao'})
        ambiente.start()
        self.addCleanup(ambiente.stop)

        from database import criar_tabelas, conectar
        import seguranca
        criar_tabelas()
        self.db = conectar()
        self.addCleanup(self.db.close)
        self.senha = secrets.token_urlsafe(24)
        seguranca.criar_tabela_usuarios(self.db)
        seguranca.salvar_usuario(self.db, 'teste_admin', self.senha, 'admin')
        with self.db:
            self.db.execute(
                'INSERT INTO produtos(id,nome,preco,quantidade,custo) VALUES (?,?,?,?,?)',
                ('a', 'Pastilha TESTE', 35, 7, 20),
            )
        falhas = patch.dict(seguranca._falhas, {}, clear=True)
        falhas.start()
        self.addCleanup(falhas.stop)

        # Importar app cria tabelas; por isso só o importamos na pasta temporária.
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = importlib.import_module('app').app
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()

    def entrar(self, client=None):
        client = client or self.client
        resposta = client.post('/', data={'usuario': 'teste_admin', 'senha': self.senha})
        self.assertEqual((resposta.status_code, resposta.location), (302, '/home'))
        return resposta

    def cookie(self):
        return self.client.get_cookie(self.app.config['SESSION_COOKIE_NAME']).value

    def cliente_com_cookie(self, valor):
        client = self.app.test_client()
        client.set_cookie(self.app.config['SESSION_COOKIE_NAME'], valor)
        return client

    def conferir_login_sem_menu(self, client):
        resposta = client.get('/')
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)
        self.assertIn('Entrar no MotoERP', html)
        self.assertNotIn('<header class="topbar">', html)

    def test_anonimo_nao_acessa_paginas_ou_notificacoes(self):
        self.conferir_login_sem_menu(self.client)
        for caminho in self.PAGINAS:
            with self.subTest(caminho=caminho):
                resposta = self.client.get(caminho)
                self.assertEqual((resposta.status_code, resposta.location), (302, '/'))
        self.assertEqual(self.client.get('/api/notificacoes').status_code, 401)

    def test_login_valido_e_formulario_sem_menu_duplicado(self):
        resposta = self.entrar()
        self.assertIn('HttpOnly', resposta.headers['Set-Cookie'])
        self.assertIn('SameSite=Lax', resposta.headers['Set-Cookie'])
        with self.client.session_transaction() as sess:
            self.assertEqual(sess['user'], 'teste_admin')
            self.assertEqual(sess['tipo'], 'admin')
            self.assertEqual(sess['instancia_login'], self.app.config['INSTANCIA_LOGIN'])
        self.assertEqual(self.client.get('/home').status_code, 200)
        for metodo in ('get', 'post'):
            with self.subTest(metodo=metodo):
                resposta = getattr(self.client, metodo)('/')
                self.assertEqual((resposta.status_code, resposta.location), (302, '/home'))

    def test_senha_incorreta_nao_autentica(self):
        resposta = self.client.post('/', data={'usuario': 'teste_admin', 'senha': 'incorreta'})
        self.assertIn('Usuário ou senha incorretos.', resposta.get_data(as_text=True))
        self.assertEqual(self.client.get('/home').location, '/')
        with self.client.session_transaction() as sess:
            self.assertNotIn('user', sess)
            self.assertNotIn('instancia_login', sess)

    def test_logout_encerra_acesso_deste_navegador(self):
        self.entrar()
        resposta = self.client.get('/logout')
        self.assertEqual((resposta.status_code, resposta.location), (302, '/'))
        self.assertEqual(self.client.get('/home').location, '/')
        self.assertEqual(self.client.get('/api/notificacoes').status_code, 401)
        self.conferir_login_sem_menu(self.client)
        with self.client.session_transaction() as sess:
            self.assertNotIn('user', sess)
            self.assertNotIn('instancia_login', sess)

    def test_cookie_da_versao_anterior_exige_novo_login(self):
        with self.client.session_transaction() as sess:
            sess.update(user='teste_admin', tipo='admin', csrf='token-antigo')
            sess.permanent = True
        cookie_antigo = self.cookie()
        for caminho in ('/', '/home', '/api/notificacoes'):
            with self.subTest(caminho=caminho):
                client = self.cliente_com_cookie(cookie_antigo)
                if caminho == '/':
                    self.conferir_login_sem_menu(client)
                elif caminho == '/home':
                    self.assertEqual(client.get(caminho).location, '/')
                else:
                    self.assertEqual(client.get(caminho).status_code, 401)

    def test_cookie_adulterado_nao_autentica(self):
        self.entrar()
        client = self.cliente_com_cookie(self.cookie() + 'adulterado')
        self.assertEqual(client.get('/home').location, '/')
        self.conferir_login_sem_menu(client)

    def test_reinicio_bloqueia_todas_as_paginas_e_api(self):
        self.entrar()
        cookie_antigo = self.cookie()
        with patch.dict(self.app.config, {'INSTANCIA_LOGIN': secrets.token_urlsafe(32)}):
            for caminho in self.PAGINAS:
                with self.subTest(caminho=caminho):
                    client = self.cliente_com_cookie(cookie_antigo)
                    resposta = client.get(caminho)
                    self.assertEqual((resposta.status_code, resposta.location), (302, '/'))
            client = self.cliente_com_cookie(cookie_antigo)
            self.assertEqual(client.get('/api/notificacoes').status_code, 401)
            self.conferir_login_sem_menu(self.cliente_com_cookie(cookie_antigo))

    def test_post_de_sessao_anterior_nao_modifica_dados(self):
        self.entrar()
        self.client.get('/pedidos')
        self.client.get('/assistente')
        with self.client.session_transaction() as sess:
            tokens = dict(sess)
        cookie_antigo = self.cookie()
        tabelas = ('produtos', 'movimentacoes', 'pedidos', 'pedido_itens', 'vendas', 'atendimentos', 'assistente_conversas')

        def dados_salvos():
            return {t: self.db.execute('SELECT * FROM ' + t).fetchall() for t in tabelas}

        antes = dados_salvos()
        caminhos = (
            '/add_produto', '/produtos/a/editar', '/delete_produto/a', '/movimentar',
            '/pedidos', '/vendas', '/atendimento', '/assistente', '/api/notificacoes/1/ler',
        )
        with patch.dict(self.app.config, {'INSTANCIA_LOGIN': secrets.token_urlsafe(32)}), patch('app.responder') as modelo:
            for caminho in caminhos:
                with self.subTest(caminho=caminho):
                    client = self.cliente_com_cookie(cookie_antigo)
                    token = tokens['pedido_csrf'] if caminho == '/pedidos' else tokens['assistente_csrf'] if caminho == '/assistente' else tokens['csrf']
                    resposta = client.post(caminho, data={
                        'csrf': token, 'produto_id': 'a', 'quantidade': '1', 'tipo': 'saida',
                        'acao': 'criar', 'cliente': 'Cliente indevido', 'preco_visto': '3500',
                        'venda_token': 't' * 32, 'id': 'indevido', 'nome': 'Produto indevido',
                        'preco': '35', 'custo': '20', 'estoque_minimo': '1',
                    })
                    self.assertEqual((resposta.status_code, resposta.location), (302, '/'))
            modelo.assert_not_called()
        self.assertEqual(dados_salvos(), antes)

    def test_reinicio_real_entre_processos_e_novo_login(self):
        # Cada subprocesso importa o app do zero, usando o MESMO banco e chave.
        # O cookie viaja só pelo stdin/stdout capturado; não há servidor externo.
        codigo = '''
import json, sys
sys.path.insert(0, sys.argv[1])
from app import app
entrada = json.load(sys.stdin)
client = app.test_client()
saida = {}
if entrada.get('cookie'):
    client.set_cookie(app.config['SESSION_COOKIE_NAME'], entrada['cookie'])
    r = client.get('/home')
    saida['acesso_anterior'] = [r.status_code, r.location]
    saida['menu_antes_do_login'] = '<header class="topbar">' in client.get('/').get_data(as_text=True)
r = client.post('/', data={'usuario': 'teste_admin', 'senha': entrada['senha']})
saida['novo_login'] = [r.status_code, r.location]
saida['home'] = client.get('/home').status_code
saida['cookie'] = client.get_cookie(app.config['SESSION_COOKIE_NAME']).value
print(json.dumps(saida))
'''

        def processo(entrada):
            resultado = subprocess.run(
                [sys.executable, '-c', codigo, str(ROOT)], input=json.dumps(entrada),
                text=True, capture_output=True, check=True, timeout=30,
            )
            return json.loads(resultado.stdout)

        banco_antes = self.db.execute('SELECT id, quantidade FROM produtos').fetchall()
        primeiro = processo({'senha': self.senha})
        self.assertEqual(primeiro['novo_login'], [302, '/home'])
        self.assertEqual(primeiro['home'], 200)
        segundo = processo({'senha': self.senha, 'cookie': primeiro['cookie']})
        self.assertEqual(segundo['acesso_anterior'], [302, '/'])
        self.assertFalse(segundo['menu_antes_do_login'])
        self.assertEqual(segundo['novo_login'], [302, '/home'])
        self.assertEqual(segundo['home'], 200)
        self.assertEqual(self.db.execute('SELECT id, quantidade FROM produtos').fetchall(), banco_antes)


if __name__ == '__main__':
    unittest.main()
