"""Testes da central: banco temporário, Ollama simulado e rotas quando Flask disponível."""
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database import criar_tabelas, conectar
from isolamento_sqlite import proteger_sqlite
from models import atendimento as central
from models.assistente import ErroAssistente, catalogo
from models.conversa import responder
from models.pedido import reservado, criar_pedido
from jinja2 import Environment, FileSystemLoader, select_autoescape

try:
    import flask
    TEM_FLASK = True
except ImportError:
    TEM_FLASK = False


class AtendimentoTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(pasta.name)
        self.enterContext(proteger_sqlite(pasta.name))
        criar_tabelas()
        self.db = conectar()
        self.addCleanup(self.db.close)
        self.db.executemany('INSERT INTO produtos(id,nome,preco,quantidade,custo) VALUES (?,?,?,?,?)',
                            [('a','Pastilha',35,7,20),('b','Capacete',500,3,300)])
        self.db.commit()
        self.a = self.criar('admin', 'Cliente A')
        self.b = self.criar('admin', 'Cliente B')

    def criar(self, usuario, cliente):
        with self.db:
            return central.criar_atendimento(self.db.cursor(), usuario, cliente)

    def ler(self, cid, usuario='admin'):
        return central.carregar(self.db.cursor(), usuario, cid)

    def analisar(self, cid, mensagem, itens, intencao='pedido'):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            estado, versao = central.iniciar_analise(self.db.cursor(), 'admin', cid, self.ler(cid)['versao'])
        produtos = catalogo(self.db.cursor())
        resposta = dict(intencao=intencao, itens=[dict(id=p, quantidade=q) for p,q in itens])
        with patch('models.assistente.chamar_ollama', return_value=resposta) as modelo:
            novo, apto = responder(mensagem, produtos, estado)
        with self.db:
            central.salvar_resposta(self.db.cursor(), 'admin', cid, versao, novo, apto, produtos)
        return modelo.call_args.args[2]

    def confirmar(self, cid, token=None, usuario='admin', conferido=True):
        r = self.ler(cid)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            return central.confirmar(self.db.cursor(), usuario, cid, r['versao'], token or r['proposta']['token'], conferido)

    def test_isolamento_e_persistencia(self):
        self.analisar(self.a, 'Tem pastilha?', [('a',0)], 'consulta')
        ctx = self.analisar(self.b, 'Quero capacete', [('b',1)])
        self.assertEqual(ctx['historico'], [])
        ctx = self.analisar(self.a, 'Quero duas', [('a',2)])
        self.assertEqual(ctx['foco'], ['a'])
        self.assertEqual(self.ler(self.a)['estado']['carrinho'], [['a',2]])
        self.assertEqual(self.ler(self.b)['estado']['carrinho'], [['b',1]])
        self.assertNotEqual(self.ler(self.a)['proposta']['token'], self.ler(self.b)['proposta']['token'])
        with contextlib.closing(conectar()) as nova:
            self.assertEqual(central.carregar(nova.cursor(), 'admin', self.a), self.ler(self.a))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM pedidos').fetchone()[0], 0)

    def test_usuario_e_busca(self):
        c = self.criar('operador', 'Cliente secreto')
        self.assertIsNone(self.ler(c))
        self.assertEqual([r['id'] for r in central.listar(self.db.cursor(), 'admin', 'Cliente A')], [self.a])
        self.assertEqual([r['id'] for r in central.listar(self.db.cursor(), 'operador')], [c])
        self.assertEqual(central.listar(self.db.cursor(), 'admin', '%'), [])
        with self.assertRaises(central.ErroAtendimento):
            with self.db: central.iniciar_analise(self.db.cursor(), 'operador', self.a, 0)

    def test_confirmacao_e_origem(self):
        self.analisar(self.a, 'Quero duas', [('a',2)])
        self.analisar(self.b, 'Quero capacete', [('b',1)])
        token = self.ler(self.a)['proposta']['token']
        with self.assertRaises(central.ErroAtendimento): self.confirmar(self.b, token)
        with self.assertRaises(central.ErroAtendimento): self.confirmar(self.a, usuario='operador')
        with self.assertRaises(central.ErroAtendimento): self.confirmar(self.a, conferido=False)
        n = self.confirmar(self.a)
        self.assertEqual(self.db.execute('SELECT cliente,status FROM pedidos WHERE id=?',(n,)).fetchone(), ('Cliente A','reservado'))
        self.assertEqual(reservado(self.db.cursor(), 'a'), 2)
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos WHERE id="a"').fetchone()[0], 7)
        self.assertEqual(self.db.execute('SELECT pedido_id FROM assistente_confirmacoes WHERE token=?',(token,)).fetchone(), (n,))
        self.assertEqual(self.ler(self.a)['estado']['carrinho'], [])
        self.assertEqual(self.ler(self.b)['estado']['carrinho'], [['b',1]])
        with self.assertRaises(central.ErroAtendimento): self.confirmar(self.a, token)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM pedidos').fetchone()[0], 1)

    def test_revalidacao_preco_estoque_expiracao(self):
        self.analisar(self.a, 'Quero cinco', [('a',5)])
        with self.db: self.db.execute('UPDATE produtos SET preco=40 WHERE id="a"')
        self.assertIsNone(central.proposta_visivel(self.ler(self.a), catalogo(self.db.cursor())))
        with self.assertRaises(central.ErroAtendimento): self.confirmar(self.a)
        self.analisar(self.a, 'Quero cinco', [('a',5)])
        with patch('models.atendimento.time.time', return_value=self.ler(self.a)['proposta']['expira']+1):
            with self.assertRaises(central.ErroAtendimento): self.confirmar(self.a)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            criar_pedido(self.db.cursor(), 'Outro', [('a',4)], 'admin')
        with self.assertRaises(ValueError): self.confirmar(self.a)
        self.assertEqual(reservado(self.db.cursor(), 'a'),4)

    def test_versao_e_resposta_atrasada(self):
        self.analisar(self.a, 'Quero duas', [('a',2)])
        antiga = self.ler(self.a)
        with self.db:
            estado, v1 = central.iniciar_analise(self.db.cursor(), 'admin', self.a, antiga['versao'])
        self.assertIsNone(self.ler(self.a)['proposta'])
        with self.assertRaises(central.ErroAtendimento): self.confirmar(self.a, antiga['proposta']['token'])
        with self.assertRaises(central.ErroAtendimento):
            with self.db: central.iniciar_analise(self.db.cursor(), 'admin', self.a, antiga['versao'])
        with self.db:
            _, v2 = central.iniciar_analise(self.db.cursor(), 'admin', self.a, v1)
            central.salvar_resposta(self.db.cursor(), 'admin', self.a, v2, estado, False, {})
        with self.assertRaises(central.ErroAtendimento):
            with self.db: central.salvar_resposta(self.db.cursor(), 'admin', self.a, v1, estado, False, {})

    def test_migracao_preserva_conversa_antiga(self):
        with self.db:
            self.db.execute('INSERT INTO assistente_conversas VALUES (?,?,?,?)', ('legado','admin',1,'{}'))
        criar_tabelas()
        self.assertEqual(self.db.execute('SELECT versao FROM assistente_conversas WHERE id="legado"').fetchone(),(1,))
        self.assertEqual(len(central.listar(self.db.cursor(), 'admin')),2)

    def test_template(self):
        c = self.criar('admin', '<script>alert(1)</script>')
        self.analisar(c, 'Quero duas', [('a',2)])
        env = Environment(loader=FileSystemLoader(str(ROOT/'templates')), autoescape=select_autoescape())
        env.globals.update(url_for=lambda *a,**k:'#',csrf_token=lambda:'csrf',session={'user':'admin','tipo':'admin'},request=type('R',(),{'path':'/atendimento'})(),get_flashed_messages=lambda **k:[])
        env.filters.update(data_br=lambda v:v,centavos_real=lambda v:f'R$ {v/100:.2f}')
        atual = self.ler(c); produtos = catalogo(self.db.cursor())
        from models.conversa import linhas_carrinho
        html = env.get_template('atendimento.html').render(atendimentos=central.listar(self.db.cursor(),'admin'), atual=atual,busca='',linhas=linhas_carrinho(atual['estado'],produtos),total=7000,proposta=central.proposta_visivel(atual,produtos))
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('Confirmar e reservar pedido', html)
        self.assertIn('R$ 70.00', html)
        vazio = env.get_template('atendimento.html').render(atendimentos=[],atual=None,busca='',linhas=[],total=0,proposta=None)
        self.assertIn('Selecione ou crie um atendimento',vazio)

    def cliente_http(self, usuario='admin'):
        import importlib
        with patch.dict(os.environ, {'MOTOERP_SECRET_KEY':'teste-local-nao-usar-em-producao'}), contextlib.redirect_stdout(io.StringIO()):
            app = importlib.import_module('app').app
        app.config['TESTING'] = True
        client = app.test_client()
        if usuario:
            with client.session_transaction() as sess:
                sess.update(user=usuario, tipo='admin', csrf='teste-csrf', instancia_login=app.config['INSTANCIA_LOGIN'])
        return client

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_busca_permanece_apos_acao_na_conversa(self):
        client = self.cliente_http()
        busca = 'Cliente A & Cia'
        cid = self.criar('admin', busca)
        pagina = client.get('/atendimento', query_string={'busca': busca}).get_data(as_text=True)
        self.assertIn('action="/atendimento?busca=Cliente+A+%26+Cia#conversa"', pagina)

        resposta = client.post('/atendimento', query_string={'busca': busca}, data={
            'acao': 'assumir', 'cid': cid, 'versao': '0', 'csrf': 'teste-csrf',
        })
        self.assertEqual(parse_qs(urlsplit(resposta.location).query), {'cid': [cid], 'busca': [busca]})
        pagina = client.get(resposta.location).get_data(as_text=True)
        self.assertIn('Devolver à IA', pagina)
        self.assertNotIn('>Cliente B<', pagina)

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_carrinho_distingue_catalogo_indisponivel_de_produto_removido(self):
        client = self.cliente_http()
        self.analisar(self.a, 'Quero duas', [('a', 2)])
        with self.db:
            central.assumir(self.db.cursor(), 'admin', self.a, self.ler(self.a)['versao'])
            self.db.executemany('INSERT INTO produtos(id,nome,preco,quantidade) VALUES (?,?,1,1)',
                                [(f'teste-{n}', f'Produto {n}') for n in range(79)])

        pagina = client.get('/atendimento', query_string={'cid': self.a}).get_data(as_text=True)
        self.assertIn('Catálogo indisponível', pagina)
        self.assertIn('disabled>Revisar carrinho', pagina)
        self.assertNotIn('Produto removido do catálogo', pagina)
        self.assertNotIn('Confirmar e reservar pedido', pagina)

        with self.db:
            self.db.execute("DELETE FROM produtos WHERE id='a'")
        pagina = client.get('/atendimento', query_string={'cid': self.a}).get_data(as_text=True)
        self.assertIn('Produto removido do catálogo', pagina)
        self.assertNotIn('Catálogo indisponível', pagina)
        self.assertNotIn('disabled>Revisar carrinho', pagina)

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_falha_do_ollama_preserva_uma_unica_mensagem(self):
        client = self.cliente_http()
        for canal in ('local', 'whatsapp_simulado'):
            with self.subTest(canal=canal):
                criacao = client.post('/atendimento', data={
                    'acao': 'criar', 'cliente': 'Cliente Fictício', 'canal': canal, 'csrf': 'teste-csrf',
                })
                cid = parse_qs(urlsplit(criacao.location).query)['cid'][0]
                dados = {'acao': 'analisar', 'cid': cid, 'versao': '0', 'csrf': 'teste-csrf',
                         'mensagem': 'Tem pastilha para a minha moto?'}
                with patch('models.assistente.chamar_ollama', side_effect=ErroAssistente('Ollama indisponível.')):
                    pagina = client.post('/atendimento', data=dados, follow_redirects=True).get_data(as_text=True)
                    # Repetir o POST antigo não pode gravar de novo a mensagem recebida.
                    client.post('/atendimento', data=dados)
                self.assertIn('Ollama indisponível.', pagina)
                self.assertIn(dados['mensagem'], pagina)
                self.assertEqual(self.ler(cid)['estado']['historico'], [
                    {'role': 'cliente', 'texto': dados['mensagem']},
                ])

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_whatsapp_simulado_consulta_preco_e_saldo_disponivel(self):
        with self.db:
            criar_pedido(self.db.cursor(), 'Outra cliente', [('a', 2)], 'admin')
        client = self.cliente_http()
        pagina = client.get('/atendimento').get_data(as_text=True)
        self.assertTrue('name="canal"' in pagina, 'O formulário deve oferecer a escolha de canal.')

        criacao = client.post('/atendimento', data={
            'acao': 'criar', 'cliente': 'Cliente Fictício',
            'canal': 'whatsapp_simulado', 'csrf': 'teste-csrf',
        })
        cid = parse_qs(urlsplit(criacao.location).query)['cid'][0]
        with patch('models.assistente.chamar_ollama', return_value={
            'intencao': 'consulta', 'itens': [{'id': 'a', 'quantidade': 0}],
        }) as ollama:
            client.post('/atendimento', data={
                'acao': 'analisar', 'cid': cid, 'versao': '0',
                'mensagem': 'Tem pastilha?', 'csrf': 'teste-csrf',
            })

        self.assertEqual(ollama.call_args.args[2], {'historico': [], 'carrinho': [], 'foco': []})
        pagina = client.get(criacao.location).get_data(as_text=True)
        self.assertIn('Canal: WhatsApp simulado', pagina)
        self.assertIn('Tem pastilha?', pagina)
        self.assertIn('Pastilha: R$ 35,00 cada, 5 disponíveis', pagina)
        self.assertNotIn('Confirmar e reservar pedido', pagina)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM pedidos').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT quantidade FROM produtos WHERE id=?', ('a',)).fetchone()[0], 7)

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_whatsapp_simulado_rejeita_canal_e_mensagens_invalidos(self):
        client = self.cliente_http()
        dados = {'acao': 'criar', 'cliente': 'Cliente Fictício', 'csrf': 'teste-csrf'}
        invalido = client.post('/atendimento', data={**dados, 'canal': 'externo'}, follow_redirects=True)
        self.assertIn('Selecione um canal de atendimento válido.', invalido.get_data(as_text=True))
        self.assertNotIn('Cliente Fictício', invalido.get_data(as_text=True))

        criacao = client.post('/atendimento', data={**dados, 'canal': 'whatsapp_simulado'})
        cid = parse_qs(urlsplit(criacao.location).query)['cid'][0]
        for mensagem in ('   ', 'a' * 1001):
            with self.subTest(tamanho=len(mensagem)), patch(
                'models.assistente.chamar_ollama', side_effect=AssertionError('Ollama chamado para texto inválido'),
            ):
                resposta = client.post('/atendimento', data={
                    'acao': 'analisar', 'cid': cid, 'versao': '0',
                    'mensagem': mensagem, 'csrf': 'teste-csrf',
                }, follow_redirects=True)
                self.assertIn('Digite uma mensagem de 1 a 1000 caracteres.', resposta.get_data(as_text=True))
        self.assertIn('Nenhuma mensagem ainda.', client.get(criacao.location).get_data(as_text=True))

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_atendimento_antigo_sem_canal_aparece_como_local(self):
        with self.db:
            self.db.execute('UPDATE atendimentos SET estado=? WHERE id=?', (
                '{"historico":[{"role":"cliente","texto":"Olá, preciso de ajuda."}],"carrinho":[],"foco":[]}',
                self.a,
            ))
        client = self.cliente_http()
        pagina = client.get('/atendimento', query_string={'cid': self.a}).get_data(as_text=True)
        self.assertIn('Canal: Local', pagina)
        self.assertIn('Olá, preciso de ajuda.', pagina)

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: teste HTTP não executado')
    def test_rotas(self):
        client = self.cliente_http(usuario=None)
        self.assertEqual(client.get('/atendimento').status_code,302)
        client = self.cliente_http()
        self.assertEqual(client.get('/atendimento').status_code,200)
        client.post('/atendimento',data={'acao':'criar','cliente':'Rejeitado','csrf':'errado'})
        self.assertEqual(len(central.listar(self.db.cursor(),'admin')),2)
        r = client.post('/atendimento',data={'acao':'criar','cliente':'Cliente HTTP','csrf':'teste-csrf'})
        self.assertEqual(r.status_code,302)
        cid = central.listar(self.db.cursor(),'admin','Cliente HTTP')[0]['id']
        with patch('models.assistente.chamar_ollama',return_value={'intencao':'pedido','itens':[{'id':'a','quantidade':2}]}):
            client.post('/atendimento',data={'acao':'analisar','cid':cid,'versao':'0','mensagem':'duas pastilhas','csrf':'teste-csrf'})
        atual = self.ler(cid)
        self.assertIn('Confirmar e reservar pedido',client.get(r.location).get_data(as_text=True))
        dados={'acao':'confirmar','cid':cid,'versao':str(atual['versao']),'proposta':atual['proposta']['token'],'conferido':'sim','csrf':'teste-csrf'}
        client.post('/atendimento',data=dados);client.post('/atendimento',data=dados)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM pedidos').fetchone()[0],1)
        with client.session_transaction() as sess: sess.update(user='operador',tipo='operador')
        self.assertEqual(client.get(r.location).status_code,404)
        self.assertNotIn('Cliente HTTP',client.get('/atendimento').get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
