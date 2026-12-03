"""Testes do sino: migração, transações, leitura individual e rotas."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database import conectar, criar_tabelas
from models.pedido import criar_pedido, mudar_status
from models.notificacao import consultar, marcar_lida
from models import atendimento as central
from models.assistente import catalogo
from models.conversa import responder
from jinja2 import Environment, FileSystemLoader, select_autoescape
try:
    import flask
    TEM_FLASK = True
except ImportError:
    TEM_FLASK = False


class NotificacaoTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(pasta.name)
        criar_tabelas()
        self.db = conectar()
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute('INSERT INTO produtos(id,nome,preco,quantidade,custo) VALUES (?,?,?,?,?)',
                            ('a','Pastilha',35,200,20))

    def pedido(self, qtd=2, cliente='Cliente A'):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            return criar_pedido(self.db.cursor(), cliente, [('a',qtd)], 'admin')

    def dados(self, usuario='operador'):
        with contextlib.closing(conectar()) as conn:
            conn.execute('BEGIN')
            return consultar(conn.cursor(), usuario)

    def test_novo_pedido_total_e_status(self):
        n = self.pedido()
        dados = self.dados()
        self.assertEqual((dados['nao_lidas'], dados['ultimo_id']), (1,n))
        item = dados['itens'][0]
        self.assertEqual((item['total_centavos'],item['origem'],item['status']), (7000,'Pedido manual','reservado'))
        with self.db:
            mudar_status(self.db.cursor(),n,'cancelado','admin',None)
        self.assertEqual(self.dados()['itens'][0]['status'],'cancelado')
        self.assertEqual(self.dados()['nao_lidas'],1)

    def test_leitura_individual_e_idempotente(self):
        n = self.pedido()
        with self.db:
            self.assertTrue(marcar_lida(self.db.cursor(),'admin',n))
            self.assertTrue(marcar_lida(self.db.cursor(),'admin',n))
            self.assertFalse(marcar_lida(self.db.cursor(),'admin',999))
        self.assertEqual(self.dados('admin')['nao_lidas'],0)
        self.assertEqual(self.dados('operador')['nao_lidas'],1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM notificacoes_lidas').fetchone()[0],1)
        self.assertEqual(self.db.execute('SELECT status FROM pedidos').fetchone()[0],'reservado')

    def test_rollback_e_estoque_insuficiente(self):
        self.db.execute('BEGIN IMMEDIATE')
        criar_pedido(self.db.cursor(),'Teste rollback',[('a',1)],'admin')
        self.db.rollback()
        self.assertEqual(self.dados()['nao_lidas'],0)
        with self.assertRaises(ValueError): self.pedido(201)
        self.assertEqual(self.dados()['nao_lidas'],0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM pedidos').fetchone()[0],0)

    def test_migracao_sem_notificar_pedidos_antigos(self):
        with self.db:
            self.db.execute('DROP TRIGGER notificar_novo_pedido')
        antigo = self.pedido()
        criar_tabelas(); criar_tabelas()
        self.assertEqual(self.dados()['nao_lidas'],0)
        novo = self.pedido()
        self.assertNotEqual(antigo,novo)
        self.assertEqual([i['pedido_id'] for i in self.dados()['itens']],[novo])
        criar_tabelas()
        self.assertEqual(self.dados()['nao_lidas'],1)

    def test_central_notifica_apenas_apos_confirmacao(self):
        with self.db:
            cid = central.criar_atendimento(self.db.cursor(),'admin','Cliente IA')
            estado, versao = central.iniciar_analise(self.db.cursor(),'admin',cid,0)
        produtos = catalogo(self.db.cursor())
        with patch('models.assistente.chamar_ollama', return_value={'intencao':'pedido','itens':[{'id':'a','quantidade':2}]}):
            novo, apto = responder('Quero duas pastilhas',produtos,estado)
        with self.db: central.salvar_resposta(self.db.cursor(),'admin',cid,versao,novo,apto,produtos)
        self.assertEqual(self.dados()['nao_lidas'],0)
        atual = central.carregar(self.db.cursor(),'admin',cid)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            n = central.confirmar(self.db.cursor(),'admin',cid,atual['versao'],atual['proposta']['token'],True)
        self.assertEqual(self.dados()['itens'][0]['origem'],'Assistente IA')
        self.assertEqual(self.dados()['ultimo_id'],n)
        with self.assertRaises(ValueError):
            with self.db: central.confirmar(self.db.cursor(),'admin',cid,atual['versao'],atual['proposta']['token'],True)
        self.assertEqual(self.dados()['nao_lidas'],1)

    def test_limite_lista_nao_limita_contador(self):
        for i in range(53): self.pedido(1)
        dados = self.dados()
        self.assertEqual(dados['nao_lidas'],53)
        self.assertEqual(len(dados['itens']),50)
        n = dados['itens'][0]['pedido_id']
        with self.db: marcar_lida(self.db.cursor(),'operador',n)
        self.assertEqual(self.dados()['nao_lidas'],52)
        self.assertNotIn(n,[i['pedido_id'] for i in self.dados()['itens']])

    def test_template_e_ancora(self):
        env = Environment(loader=FileSystemLoader(str(ROOT/'templates')), autoescape=select_autoescape())
        env.globals.update(url_for=lambda *a,**k:'#',csrf_token=lambda:'csrf',session={'user':'admin','tipo':'admin'},request=type('R',(),{'path':'/pedidos'})(),get_flashed_messages=lambda **k:[])
        env.filters.update(data_br=lambda v:v,real=lambda v:str(v))
        html = env.get_template('pedidos.html').render(produtos=[],pedidos=[(7,'<script>alert(1)</script>','reservado','2026-12-01 12:00','admin')],itens={7:[('Pastilha',2,3500)]},transicoes={},csrf='x')
        self.assertIn('id="pedido-7"',html)
        self.assertIn('id="notif-sino"',html)
        self.assertIn('&lt;script&gt;',html)
        env.globals['session']={}
        self.assertNotIn('id="notif-sino"',env.get_template('base.html').render())

    @unittest.skipUnless(TEM_FLASK,'Flask indisponível: teste HTTP não executado')
    def test_rotas_autenticacao_csrf_e_leitura(self):
        import importlib
        with patch.dict(os.environ, {'MOTOERP_SECRET_KEY':'teste-local-nao-usar-em-producao'}), contextlib.redirect_stdout(io.StringIO()):
            app = importlib.import_module('app').app
        app.config['TESTING'] = True
        n = self.pedido()
        client = app.test_client()
        self.assertEqual(client.get('/api/notificacoes').status_code,401)
        with client.session_transaction() as sess: sess.update(user='admin',tipo='admin',csrf='teste-csrf',instancia_login=app.config['INSTANCIA_LOGIN'])
        r = client.get('/api/notificacoes')
        self.assertEqual(r.json['nao_lidas'],1)
        self.assertEqual(r.headers['Cache-Control'],'no-store')
        url = f'/api/notificacoes/{n}/ler'
        self.assertEqual(client.get(url).status_code,405)
        self.assertEqual(client.post(url,data={'csrf':'errado'}).status_code,302)
        self.assertEqual(self.dados('admin')['nao_lidas'],1)
        self.assertEqual(client.post(url,data={'csrf':'teste-csrf'}).status_code,200)
        self.assertEqual(client.get('/api/notificacoes').json['nao_lidas'],0)
        with client.session_transaction() as sess: sess.update(user='operador',tipo='operador')
        self.assertEqual(client.get('/api/notificacoes').json['nao_lidas'],1)


if __name__ == '__main__':
    unittest.main()
