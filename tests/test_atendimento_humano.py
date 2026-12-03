"""Valida a transição de atendimento e o isolamento em banco temporário."""
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database import criar_tabelas, conectar
from models import atendimento as central
from models.assistente import catalogo
from models.conversa import responder, linhas_carrinho
from jinja2 import Environment, FileSystemLoader, select_autoescape

try:
    import flask
    TEM_FLASK = True
except ImportError:
    TEM_FLASK = False


class AtendimentoHumanoTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(pasta.name)
        criar_tabelas()
        self.db = conectar()
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute('INSERT INTO produtos(id,nome,preco,quantidade,custo) VALUES (?,?,?,?,?)', ('a','Pastilha',35,7,20))
            self.cid = central.criar_atendimento(self.db.cursor(), 'admin', 'Cliente TESTE')
            self.outro = central.criar_atendimento(self.db.cursor(), 'operador', 'Outro cliente')

    def ler(self):
        return central.carregar(self.db.cursor(), 'admin', self.cid)

    def acao(self, fn, *args, versao=None, usuario='admin'):
        if versao is None:
            versao = self.ler()['versao']
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            return fn(self.db.cursor(), usuario, self.cid, versao, *args)

    def montar(self):
        estado, versao = self.acao(central.receber_mensagem, 'Quero duas pastilhas')
        produtos = catalogo(self.db.cursor())
        novo, apto = responder('Quero duas pastilhas', produtos, estado,
            modelo=lambda *_: {'intencao':'pedido','itens':[{'id':'a','quantidade':2}]})
        self.acao(central.salvar_resposta, novo, apto, produtos, versao=versao)
        self.assertEqual([m['role'] for m in self.ler()['estado']['historico']], ['cliente','assistente'])
        return self.ler()['proposta']['token']

    def test_frases_explicitas(self):
        for frase in ['Gostaria de falar com um vendedor.', 'Quero falar com uma pessoa real', 'chama um atendente', 'ATENDIMENTO HUMANO', 'Quero atendimento humano', 'me passa um funcionário']:
            with self.subTest(frase=frase): self.assertTrue(central.solicita_humano(frase))
        for frase in ['Quero duas pastilhas', 'Não quero falar com um vendedor', 'Qual é o preço?', 'O vendedor disse que custa 35']:
            with self.subTest(frase=frase): self.assertFalse(central.solicita_humano(frase))

    def test_transferencia_preserva_carrinho_e_invalida_proposta(self):
        token = self.montar()
        anterior = self.ler()
        self.assertIsNone(self.acao(central.receber_mensagem, 'Gostaria de falar com um vendedor'))
        atual = self.ler()
        self.assertEqual(atual['modo'], 'aguardando')
        self.assertEqual(atual['estado']['carrinho'], anterior['estado']['carrinho'])
        self.assertEqual(atual['estado']['historico'][:2], anterior['estado']['historico'])
        self.assertIsNone(atual['proposta'])
        with self.assertRaises(central.ErroAtendimento): self.acao(central.confirmar, token, True)
        with self.assertRaises(central.ErroAtendimento): self.acao(central.iniciar_analise)
        self.assertEqual(central.carregar(self.db.cursor(),'operador',self.outro)['modo'], 'ia')

    def test_humano_e_retorno_ia(self):
        self.montar()
        self.acao(central.assumir)
        self.assertEqual(self.ler()['modo'], 'humano')
        self.assertIsNone(self.acao(central.receber_mensagem, 'Consegue desconto?'))
        self.acao(central.responder_humano, 'Vou verificar com o gerente.')
        self.assertEqual(self.ler()['estado']['historico'][-1], {'role':'funcionario','texto':'Vou verificar com o gerente.'})
        self.assertEqual(self.ler()['estado']['carrinho'], [['a',2]])
        with contextlib.closing(conectar()) as db:
            self.assertEqual(central.carregar(db.cursor(),'admin',self.cid)['modo'], 'humano')
        self.acao(central.devolver_ia)
        self.assertEqual(self.ler()['modo'], 'ia')
        estado, versao = self.acao(central.receber_mensagem, 'Pode fechar')
        self.assertTrue(any(m['role']=='funcionario' for m in estado['historico']))
        self.assertEqual(estado['carrinho'], [['a',2]])

    def test_resposta_atrasada_e_mensagem_preservada(self):
        estado, versao = self.acao(central.receber_mensagem, 'Quero duas pastilhas')
        # Simula outro acesso assumindo enquanto a chamada ao Ollama está em curso.
        with contextlib.closing(conectar()) as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                central.assumir(db.cursor(), 'admin', self.cid, versao)
        self.acao(central.responder_humano, 'Olá, sou o atendente.')
        anterior = self.ler()
        produtos = catalogo(self.db.cursor())
        novo, apto = responder('Quero duas pastilhas', produtos, estado,
            modelo=lambda *_: {'intencao':'pedido','itens':[{'id':'a','quantidade':2}]})
        with self.assertRaises(central.ErroAtendimento):
            self.acao(central.salvar_resposta, novo, apto, produtos, versao=versao)
        self.assertEqual(self.ler(), anterior)
        self.assertIn({'role':'cliente','texto':'Quero duas pastilhas'}, anterior['estado']['historico'])
        self.assertIsNone(anterior['proposta'])
        self.acao(central.devolver_ia)
        with self.assertRaises(central.ErroAtendimento):
            self.acao(central.salvar_resposta, novo, apto, produtos, versao=versao)

    def test_permissoes_transicoes_e_versao(self):
        for fn, args in [(central.assumir,()), (central.responder_humano,('Oi',)), (central.devolver_ia,()), (central.revisar_carrinho,({},)), (central.receber_mensagem,('Oi',))]:
            with self.subTest(fn=fn.__name__), self.assertRaises(central.ErroAtendimento):
                self.acao(fn,*args,usuario='operador')
        with self.assertRaises(central.ErroAtendimento): self.acao(central.responder_humano,'Oi')
        with self.assertRaises(central.ErroAtendimento): self.acao(central.devolver_ia)
        v = self.ler()['versao']
        self.acao(central.assumir)
        with self.assertRaises(central.ErroAtendimento): self.acao(central.devolver_ia,versao=v)
        with self.assertRaises(central.ErroAtendimento): self.acao(central.responder_humano,' ')
        with self.assertRaises(central.ErroAtendimento): self.acao(central.responder_humano,'x'*1001)
        self.assertEqual(self.ler()['modo'],'humano')

    def test_revisar_e_confirmar_carrinho_humano(self):
        antigo = self.montar()
        self.acao(central.assumir)
        self.acao(central.responder_humano, 'O valor é R$ 70,00.')
        self.acao(central.revisar_carrinho, catalogo(self.db.cursor()))
        proposta = self.ler()['proposta']
        self.assertNotEqual(antigo, proposta['token'])
        with self.assertRaises(central.ErroAtendimento): self.acao(central.confirmar, antigo, True)
        with self.assertRaises(central.ErroAtendimento): self.acao(central.confirmar, proposta['token'], False)
        n = self.acao(central.confirmar, proposta['token'], True)
        self.assertEqual(self.db.execute('SELECT cliente,status FROM pedidos WHERE id=?',(n,)).fetchone(),('Cliente TESTE','reservado'))
        self.assertEqual(self.ler()['estado']['carrinho'],[])
        self.assertEqual(self.ler()['modo'],'humano')
        with self.assertRaises(central.ErroAtendimento): self.acao(central.confirmar, proposta['token'],True)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM pedidos').fetchone()[0],1)

    def test_migracao_atendimentos_anteriores(self):
        with contextlib.closing(sqlite3.connect(':memory:')) as db:
            c = db.cursor()
            c.execute('''CREATE TABLE atendimentos (id TEXT PRIMARY KEY, usuario TEXT NOT NULL, cliente TEXT NOT NULL,
                versao INTEGER NOT NULL DEFAULT 0, estado TEXT NOT NULL, proposta TEXT, atualizado_em TEXT NOT NULL)''')
            c.execute('INSERT INTO atendimentos VALUES (?,?,?,?,?,?,?)',('antigo','admin','Cliente',3,'{"historico":[],"carrinho":[["a",2]],"foco":["a"]}',None,'2026-01-01'))
            central.criar_tabelas_atendimento(c)
            central.criar_tabelas_atendimento(c)
            atual = central.carregar(c,'admin','antigo')
            self.assertEqual(atual['modo'],'ia')
            self.assertEqual(atual['versao'],3)
            self.assertEqual(atual['estado']['carrinho'],[['a',2]])

    def test_template_estados_e_escape(self):
        self.montar()
        env = Environment(loader=FileSystemLoader(str(ROOT/'templates')),autoescape=select_autoescape())
        env.globals.update(url_for=lambda *a,**k:'#',csrf_token=lambda:'teste',session={'user':'admin','tipo':'admin'},request=type('R',(),{'path':'/atendimento'})(),get_flashed_messages=lambda **k:[])
        env.filters.update(data_br=lambda v:v,centavos_real=lambda v:f'R$ {v/100:.2f}')
        def html():
            atual = self.ler(); produtos = catalogo(self.db.cursor())
            return env.get_template('atendimento.html').render(atendimentos=central.listar(self.db.cursor(),'admin'),atual=atual,busca='',linhas=linhas_carrinho(atual['estado'],produtos),total=7000,proposta=central.proposta_visivel(atual,produtos))
        self.assertIn('Assumir atendimento',html())
        self.acao(central.receber_mensagem,'Quero falar com um vendedor')
        self.assertIn('Aguardando funcionário',html())
        self.assertNotIn('Confirmar e reservar pedido',html())
        self.acao(central.assumir)
        self.acao(central.responder_humano,'<script>alert(1)</script>')
        h = html()
        self.assertIn('Devolver à IA',h)
        self.assertIn('Enviar resposta',h)
        self.assertIn('Revisar carrinho',h)
        self.assertIn('&lt;script&gt;',h)
        self.assertNotIn('<script>alert(1)</script>',h)

    @unittest.skipUnless(TEM_FLASK,'Flask indisponível: teste HTTP não executado')
    def test_rotas_sem_ollama_e_csrf(self):
        import importlib
        with patch.dict(os.environ,{'MOTOERP_SECRET_KEY':'teste-local-nao-usar-em-producao'}),contextlib.redirect_stdout(io.StringIO()):
            app = importlib.import_module('app').app
        app.config['TESTING'] = True
        client = app.test_client()
        with client.session_transaction() as sess: sess.update(user='admin',tipo='admin',csrf='teste-csrf',instancia_login=app.config['INSTANCIA_LOGIN'])
        def post(acao, csrf='teste-csrf', **dados):
            return client.post('/atendimento',data=dict(acao=acao,csrf=csrf,cid=self.cid,versao=self.ler()['versao'],**dados))
        with patch('app.responder') as modelo:
            post('analisar',mensagem='Gostaria de falar com um vendedor')
            self.assertEqual(self.ler()['modo'],'aguardando')
            post('assumir',csrf='errado')
            self.assertEqual(self.ler()['modo'],'aguardando')
            post('assumir')
            self.assertEqual(self.ler()['modo'],'humano')
            post('analisar',mensagem='Preciso de ajuda')
            post('responder_humano',mensagem='Olá!')
            self.assertEqual(self.ler()['estado']['historico'][-1]['role'],'funcionario')
            modelo.assert_not_called()
            post('devolver_ia')
            self.assertEqual(self.ler()['modo'],'ia')
            with client.session_transaction() as sess: sess.update(user='operador',tipo='operador')
            post('assumir')
            self.assertEqual(self.ler()['modo'],'ia')


if __name__ == '__main__':
    unittest.main()
