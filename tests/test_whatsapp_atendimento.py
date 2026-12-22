"""Integração do webhook com a Central, sempre em SQLite isolado."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
from threading import Barrier
from unittest.mock import patch

from test_whatsapp_webhook import AmbienteWhatsApp, CONFIGURACAO, NUMERO, TELEFONE


class MigracaoWhatsAppTest(AmbienteWhatsApp):
    def test_migra_5b1_duas_vezes_sem_perder_mensagens(self):
        with closing(self.modulo.conectar()) as conn, conn:
            conn.execute('DROP TABLE whatsapp_mensagens_recebidas')
            conn.execute('DROP TABLE IF EXISTS whatsapp_conversas')
            conn.execute('''CREATE TABLE whatsapp_mensagens_recebidas (
                numero_id TEXT NOT NULL, mensagem_id TEXT NOT NULL, bsuid TEXT, telefone TEXT,
                texto TEXT NOT NULL, timestamp_whatsapp TEXT, PRIMARY KEY(numero_id, mensagem_id))''')
            conn.execute('INSERT INTO whatsapp_mensagens_recebidas VALUES (?, ?, NULL, ?, ?, NULL)',
                         (NUMERO, 'antes', TELEFONE, 'Histórico'))
        self.modulo.criar_tabelas()
        self.modulo.criar_tabelas()
        with closing(self.modulo.conectar()) as conn:
            self.assertEqual(conn.execute('SELECT texto, atendimento_id FROM whatsapp_mensagens_recebidas')
                             .fetchall(), [('Histórico', None)])
            self.assertEqual(conn.execute('SELECT * FROM whatsapp_conversas').fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError) as erro, conn:
                conn.execute("INSERT INTO whatsapp_conversas(atendimento_id, numero_id) VALUES ('a', ?)", (NUMERO,))
            self.assertEqual(erro.exception.sqlite_errorcode, sqlite3.SQLITE_CONSTRAINT_CHECK)

    def test_conversa_exige_atendimento_e_mensagem_vinculada_exige_conversa(self):
        with closing(self.modulo.conectar()) as conn:
            with self.assertRaises(sqlite3.IntegrityError) as erro, conn:
                conn.execute("INSERT INTO whatsapp_conversas(atendimento_id,numero_id,telefone) VALUES ('a',?,?)",
                             (NUMERO, TELEFONE))
            self.assertEqual(erro.exception.sqlite_errorcode, sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY)
            with conn:
                conn.execute("""INSERT INTO whatsapp_mensagens_recebidas(numero_id,mensagem_id,texto)
                                VALUES (?, 'm', 'pendente')""", (NUMERO,))
            with self.assertRaises(sqlite3.IntegrityError) as erro, conn:
                conn.execute("UPDATE whatsapp_mensagens_recebidas SET atendimento_id='ausente'")
            self.assertEqual(erro.exception.sqlite_errorcode, sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY)
            self.assertEqual(conn.execute('SELECT atendimento_id FROM whatsapp_mensagens_recebidas').fetchall(),
                             [(None,)])


class WhatsAppAtendimentoTest(AmbienteWhatsApp):
    def setUp(self):
        super().setUp()
        self.conn = self.enterContext(closing(self.modulo.conectar()))
        self.configurar_operadores(self.conn, 'ana', 'bia')
        self.ollama = self.enterContext(patch('models.assistente.chamar_ollama'))

    def tearDown(self):
        self.ollama.assert_not_called()

    def receber(self, *mensagens):
        self.assertEqual(self.enviar(self.corpo(mensagens)).status_code, 200)

    def vinculos(self):
        return dict(self.conn.execute('SELECT mensagem_id, atendimento_id FROM whatsapp_mensagens_recebidas'))

    def atendimentos(self):
        return self.conn.execute('SELECT * FROM atendimentos ORDER BY id').fetchall()

    def test_reentregas_simultaneas_e_mensagens_distintas_do_mesmo_cliente(self):
        simultaneas = Barrier(6, timeout=5)

        def enviar(chave):
            cliente = self.modulo.app.test_client()
            corpo = self.corpo([self.mensagem(chave, chave)])
            simultaneas.wait()
            return self.enviar(corpo, client=cliente).status_code

        with ThreadPoolExecutor(max_workers=6) as executor:
            self.assertEqual(list(executor.map(enviar, '123123')), [200] * 6)
        self.assertEqual(len(self.atendimentos()), 1)
        cid = self.vinculos()['1']
        self.assertEqual(self.vinculos(), dict.fromkeys('123', cid))
        atual = self.modulo.central.carregar(self.conn, 'ana', cid)
        self.assertCountEqual([m['texto'] for m in atual['estado']['historico']], list('123'))

    def test_falha_ao_vincular_reverte_lote_conversa_e_atendimento(self):
        corpo = self.corpo([self.mensagem('1', 'Olá'), self.mensagem('2', 'Oi')])
        self.conn.execute('''CREATE TRIGGER falha BEFORE UPDATE OF atendimento_id ON whatsapp_mensagens_recebidas
            WHEN NEW.mensagem_id='2' BEGIN SELECT RAISE(ABORT, 'falha simulada'); END''')
        with self.assertLogs(self.modulo.app.logger, 'WARNING'):
            self.assertEqual(self.enviar(corpo).status_code, 503)
        self.assertEqual(self.recebidas(), [])
        self.assertEqual(self.atendimentos(), [])
        self.assertEqual(self.conn.execute('SELECT * FROM whatsapp_conversas').fetchall(), [])
        self.conn.execute('DROP TRIGGER falha')
        self.assertEqual(self.enviar(corpo).status_code, 200)
        self.assertEqual(len(self.atendimentos()), 1)
        self.assertEqual(len(self.recebidas()), 2)

    def test_recuperacao_por_numero_no_proximo_lote_valido(self):
        mensagem = self.mensagem('id', 'Primeiro texto')
        with patch.dict(os.environ, WHATSAPP_OPERADOR=''):
            self.receber(mensagem)
        outro = {'WHATSAPP_PHONE_NUMBER_ID': '100000000000003'}
        with patch.dict(os.environ, outro), patch.dict(CONFIGURACAO, outro):
            self.receber(mensagem)
        self.assertIsNone(self.vinculos_por_numero()[NUMERO])
        self.receber(self.mensagem('id', 'Mudou', from_user_id='BR.B'))
        ids = self.vinculos_por_numero()
        self.assertNotIn(None, ids.values())
        self.assertEqual(len(set(ids.values())), 2)
        self.assertEqual(self.conn.execute('SELECT telefone FROM whatsapp_conversas WHERE numero_id=?',
                                           (NUMERO,)).fetchone(), (TELEFONE,))

    def vinculos_por_numero(self):
        return dict(self.conn.execute('SELECT numero_id, atendimento_id FROM whatsapp_mensagens_recebidas'))

    def test_lote_cria_conversa_unica_e_reentrega_nao_altera_versao_nem_carrinho(self):
        self.receber(self.mensagem('1', 'Olá'), self.mensagem('2', 'Tem óleo?'))
        cid = self.vinculos()['1']
        self.assertIsNotNone(cid)
        self.assertEqual(self.vinculos()['2'], cid)
        self.assertEqual(len(self.atendimentos()), 1)
        atual = self.modulo.central.carregar(self.conn, 'ana', cid)
        self.assertEqual(atual['modo'], 'aguardando')
        self.assertEqual(atual['estado']['canal'], 'whatsapp_oficial')
        estado = dict(atual['estado'], carrinho=[['oleo', 2]], foco=['oleo'])
        with self.conn:
            self.conn.execute('UPDATE atendimentos SET estado=? WHERE id=?', (json.dumps(estado), cid))
        antes = self.atendimentos()
        self.receber(self.mensagem('2', 'Adulterada', from_user_id='outro'))
        self.assertEqual(self.atendimentos(), antes)
        self.receber(self.mensagem('3', 'Reserve para mim'))
        self.assertEqual(self.vinculos()['3'], cid)
        depois = self.modulo.central.carregar(self.conn, 'ana', cid)
        self.assertEqual(depois['estado']['carrinho'], estado['carrinho'])
        self.assertEqual(depois['estado']['foco'], estado['foco'])
        self.assertGreater(depois['versao'], atual['versao'])

    def test_bsuid_e_telefone_completam_o_vinculo_sem_misturar_conflitos(self):
        def par(chave, bsuid, telefone):
            return self.mensagem(chave, chave, from_user_id=bsuid, **{'from': telefone})

        self.receber(self.mensagem('a', 'Um', from_user_id='BR.A'), self.mensagem('b', 'Dois'))
        a, b = self.vinculos()['a'], self.vinculos()['b']
        self.assertNotEqual(a, b)
        self.receber(par('cruzado', 'BR.A', TELEFONE))
        self.receber(par('a2', 'BR.A', '5500000000011'), par('b2', 'BR.B', TELEFONE))
        self.receber(self.mensagem('a3', 'Três', **{'from': '5500000000011'}),
                     self.mensagem('b3', 'Quatro', from_user_id='BR.B'),
                     par('troca_telefone', 'BR.A', '5500000000022'),
                     par('troca_bsuid', 'BR.C', TELEFONE))
        self.assertEqual(self.vinculos(), {'a': a, 'a2': a, 'a3': a, 'b': b, 'b2': b, 'b3': b,
                                           'cruzado': None, 'troca_telefone': None, 'troca_bsuid': None})
        self.assertEqual(len(self.atendimentos()), 2)

    def reiniciar(self):
        subprocess.run([sys.executable, '-B', '-c', 'import app; app.inicializar()'], check=True, timeout=20,
                       stdout=subprocess.DEVNULL)

    def test_dois_pares_disputando_um_vinculo_parcial_nao_escolhem_pela_ordem(self):
        self.receber(self.mensagem('1', 'Primeira'))
        cid = self.vinculos()['1']
        self.receber(self.mensagem('2', 'A', from_user_id='BR.A', **{'from': TELEFONE}),
                     self.mensagem('3', 'B', from_user_id='BR.B', **{'from': TELEFONE}),
                     self.mensagem('4', 'Sem identificação suficiente'))
        self.assertEqual(self.vinculos(), {'1': cid, '2': None, '3': None, '4': None})
        self.assertEqual(self.conn.execute('SELECT bsuid FROM whatsapp_conversas').fetchall(), [(None,)])

    def test_dois_telefones_disputando_o_mesmo_bsuid_ficam_pendentes(self):
        self.receber(self.mensagem('1', 'Primeira', from_user_id='BR.A'))
        cid = self.vinculos()['1']
        self.receber(self.mensagem('2', 'A', from_user_id='BR.A', **{'from': TELEFONE}),
                     self.mensagem('3', 'B', from_user_id='BR.A', **{'from': '5500000000022'}),
                     self.mensagem('4', 'Sem telefone', from_user_id='BR.A'))
        self.assertEqual(self.vinculos(), {'1': cid, '2': None, '3': None, '4': None})
        self.assertEqual(self.conn.execute('SELECT telefone FROM whatsapp_conversas').fetchall(), [(None,)])

    def test_identificador_parcial_ambiguo_continua_pendente_apos_reinicio(self):
        par = {'from_user_id': 'BR.A', 'from': TELEFONE}
        self.receber(self.mensagem('a', 'Seguro', **par))
        cid = self.vinculos()['a']
        self.receber(self.mensagem('b', 'Outro BSUID', **{**par, 'from_user_id': 'BR.B'}),
                     self.mensagem('c', 'Outro telefone', **{**par, 'from': '5500000000099'}))
        os.environ['WHATSAPP_OPERADOR'] = 'bia'
        self.reiniciar()
        self.receber(self.mensagem('d', 'Sem BSUID'), self.mensagem('e', 'Sem telefone', from_user_id='BR.A'),
                     self.mensagem('f', 'Par conhecido', **par))
        self.reiniciar()
        self.assertEqual(self.vinculos(), {'a': cid, 'b': None, 'c': None, 'd': None, 'e': None, 'f': cid})
        self.assertEqual(len(self.atendimentos()), 1)

    def test_recupera_pendentes_ao_reiniciar_e_preserva_proprietario(self):
        os.environ.pop('WHATSAPP_OPERADOR')
        self.receber(self.mensagem('1', 'Olá'))
        os.environ['WHATSAPP_OPERADOR'] = 'ausente'
        self.receber(self.mensagem('2', 'Ainda aqui', from_user_id='BR.A'))
        self.receber(self.mensagem('3', 'Sou eu', from_user_id='BR.A', **{'from': TELEFONE}))
        self.assertEqual(self.vinculos(), {'1': None, '2': None, '3': None})
        self.assertEqual(self.atendimentos(), [])

        os.environ['WHATSAPP_OPERADOR'] = 'ana'
        subprocess.run([sys.executable, '-B', '-c', 'import app'], check=True, timeout=20)
        self.assertEqual(self.vinculos(), {'1': None, '2': None, '3': None})
        self.reiniciar()
        cid = self.vinculos()['1']
        self.assertIsNotNone(cid)
        self.assertEqual(self.vinculos(), dict.fromkeys('123', cid))
        antes = self.atendimentos()
        os.environ['WHATSAPP_OPERADOR'] = 'bia'
        self.reiniciar()
        self.assertEqual(self.atendimentos(), antes)
        self.receber(self.mensagem('4', 'Ainda eu'), self.mensagem('5', 'Outra', from_user_id='BR.B'))
        self.assertEqual(self.vinculos()['4'], cid)
        self.assertEqual([r['id'] for r in self.modulo.central.listar(self.conn, 'ana')], [cid])
        self.assertEqual([r['id'] for r in self.modulo.central.listar(self.conn, 'bia')], [self.vinculos()['5']])

    def entrar(self, usuario):
        with self.client.session_transaction() as sessao:
            sessao.clear()
            sessao.update(user=usuario, tipo='operador', csrf='teste',
                          instancia_login=self.modulo.app.config['INSTANCIA_LOGIN'])

    def test_historico_oficial_completo_escapado_e_privado(self):
        textos = ['<script>teste</script>' + 'x' * 1200] + [f'Mensagem {i}' for i in range(22)]
        self.receber(*(self.mensagem(str(i), texto) for i, texto in enumerate(textos)))
        cid = self.vinculos()['0']
        url = '/atendimento?cid=' + cid
        self.assertEqual(self.client.get(url).status_code, 302)
        self.entrar('bia')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotIn(textos[-1], self.client.get('/atendimento?busca=Cliente').text)
        self.entrar('ana')
        resposta = self.client.get(url)
        self.assertEqual(resposta.status_code, 200)
        html = resposta.text
        self.assertEqual(html.count('class="central-mensagem autor-cliente"'), len(textos))
        self.assertIn('&lt;script&gt;teste&lt;/script&gt;' + 'x' * 1200, html)
        self.assertIn('<span class="central-resumo">Mensagem 21</span>', html)
        self.assertLess(html.index('<p>Mensagem 2</p>'), html.index('<p>Mensagem 10</p>'))
        self.assertGreaterEqual(html.count('WhatsApp oficial'), 2)
        self.assertIn('Somente leitura', html)
        for oculto in ('<script>teste', TELEFONE, 'value="whatsapp_oficial"', 'Assumir atendimento',
                       'Devolver à IA', 'name="mensagem"', 'Confirmar e reservar pedido'):
            self.assertNotIn(oculto, html)

    def test_canal_oficial_recusa_acoes_forjadas_mesmo_com_csrf_valido(self):
        self.receber(self.mensagem('a', 'Olá'))
        cid = self.vinculos()['a']
        versao = self.modulo.central.carregar(self.conn, 'ana', cid)['versao']
        antes = self.atendimentos()
        for usuario in ('bia', 'ana'):
            self.entrar(usuario)
            for acao in ('criar', 'analisar', 'assumir', 'responder_humano', 'devolver_ia',
                         'revisar_carrinho', 'confirmar'):
                with self.subTest(usuario=usuario, acao=acao):
                    resposta = self.client.post('/atendimento', data=dict(
                        csrf='teste', acao=acao, cid=cid, versao=versao, cliente='Forjado',
                        canal='whatsapp_oficial', mensagem='Reserve 2', conferido='sim'))
                    self.assertEqual(resposta.status_code, 302)
                    self.assertTrue(resposta.location.startswith('/atendimento'))
                    self.assertEqual(self.atendimentos(), antes)
        self.assertEqual(self.conn.execute('SELECT * FROM pedidos').fetchall(), [])
