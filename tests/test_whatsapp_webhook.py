"""Exercita o webhook Flask com eventos sintéticos e SQLite protegido."""

import contextlib
from concurrent.futures import ThreadPoolExecutor
import hmac
import importlib
import io
import json
import os
from threading import Barrier
import unittest
from unittest.mock import patch

from isolamento_sqlite import ambiente_sqlite_temporario
from models.pedido import criar_pedido, reservado


WEBHOOK = '/webhooks/whatsapp'
CONFIGURACAO = {
    'WHATSAPP_VERIFY_TOKEN': 'verificacao-de-teste',
    'WHATSAPP_APP_SECRET': 'assinatura-de-teste',
    'WHATSAPP_WABA_ID': '100000000000001',
    'WHATSAPP_PHONE_NUMBER_ID': '100000000000002',
}
NUMERO = CONFIGURACAO['WHATSAPP_PHONE_NUMBER_ID']
TELEFONE = '5500000000000'
HORARIO_WHATSAPP = '1760000000'


class AmbienteWhatsApp(unittest.TestCase):
    def setUp(self):
        self.enterContext(ambiente_sqlite_temporario())
        self.enterContext(patch.dict(os.environ, CONFIGURACAO, WHATSAPP_OPERADOR=''))
        with contextlib.redirect_stdout(io.StringIO()):
            self.modulo = importlib.import_module('app')
        # Outra suíte pode já ter importado o app em seu próprio banco temporário.
        self.modulo.criar_tabelas()
        self.client = self.modulo.app.test_client()

    def configurar_operadores(self, conn, responsavel, *outros):
        self.modulo.seguranca.criar_tabela_usuarios(conn)
        with conn:
            conn.executemany("INSERT INTO usuarios(usuario, senha_hash, tipo) VALUES (?, '', 'operador')",
                             [(nome,) for nome in (responsavel, *outros)])
        os.environ['WHATSAPP_OPERADOR'] = responsavel

    def verificar(self, token=CONFIGURACAO['WHATSAPP_VERIFY_TOKEN'], modo='subscribe', desafio='003421'):
        return self.client.get(WEBHOOK, query_string={
            'hub.mode': modo, 'hub.verify_token': token, 'hub.challenge': desafio,
        })

    def corpo(self, mensagens=(), **valor):
        evento = {
            'object': 'whatsapp_business_account',
            'entry': [{
                'id': CONFIGURACAO['WHATSAPP_WABA_ID'],
                'changes': [{
                    'field': 'messages',
                    'value': {
                        'metadata': {'phone_number_id': CONFIGURACAO['WHATSAPP_PHONE_NUMBER_ID']},
                        'messages': list(mensagens),
                        **valor,
                    },
                }],
            }],
        }
        return json.dumps(evento, ensure_ascii=False, indent=2).encode()

    def assinatura(self, corpo):
        segredo = CONFIGURACAO['WHATSAPP_APP_SECRET'].encode()
        return 'sha256=' + hmac.new(segredo, corpo, 'sha256').hexdigest()

    def postar(self, corpo, assinatura=None, client=None):
        cabecalhos = {} if assinatura is None else {'X-Hub-Signature-256': assinatura}
        return (client or self.client).post(WEBHOOK, data=corpo, headers=cabecalhos,
                                            content_type='application/json')

    def enviar(self, corpo, client=None):
        return self.postar(corpo, self.assinatura(corpo), client=client)

    def mensagem(self, id_mensagem, texto, **remetente):
        return {'id': id_mensagem, 'timestamp': HORARIO_WHATSAPP, 'type': 'text',
                'text': {'body': texto}, **(remetente or {'from': TELEFONE})}

    def recebidas(self):
        with contextlib.closing(self.modulo.conectar()) as conn:
            return conn.execute('''SELECT numero_id, mensagem_id, bsuid, telefone, texto, timestamp_whatsapp
                FROM whatsapp_mensagens_recebidas ORDER BY mensagem_id''').fetchall()


class WhatsAppWebhookTest(AmbienteWhatsApp):
    def test_verifica_token_e_devolve_desafio_exato(self):
        resposta = self.verificar()
        self.assertEqual((resposta.status_code, resposta.get_data()), (200, b'003421'))
        self.assertEqual(resposta.mimetype, 'text/plain')

    def test_rejeita_token_e_modo_incorretos(self):
        self.assertEqual(self.verificar(token='incorreto').status_code, 403)
        self.assertEqual(self.verificar(modo='unsubscribe').status_code, 403)
        self.assertEqual(self.verificar(desafio='').status_code, 403)

    def test_sem_configuracao_falha_fechado(self):
        for variavel in CONFIGURACAO:
            with self.subTest(variavel=variavel), patch.dict(os.environ, {variavel: ''}):
                self.assertEqual(self.verificar().status_code, 503)
                self.assertEqual(self.client.post(WEBHOOK).status_code, 503)

    def test_assinatura_valida_sobre_o_corpo_original(self):
        corpo = self.corpo(statuses=[{'id': 'wamid.saida', 'status': 'delivered'}])
        self.assertEqual(self.enviar(corpo).status_code, 200)

    def test_rejeita_assinatura_ausente_ou_invalida(self):
        corpo = self.corpo()
        for assinatura in (None, 'sha256=' + '0' * 64, 'sha1=abc', 'sha256=é'):
            with self.subTest(assinatura=assinatura):
                self.assertEqual(self.postar(corpo, assinatura).status_code, 403)

    def test_rejeita_corpo_adulterado_apenas_no_espacamento(self):
        corpo = self.corpo()
        self.assertEqual(self.postar(corpo + b'\n', self.assinatura(corpo)).status_code, 403)

    def test_persiste_duas_mensagens_de_texto_do_mesmo_lote(self):
        corpo = self.corpo([self.mensagem('wamid.1', 'Olá!'), self.mensagem('wamid.2', 'Tem pastilha?')])
        self.assertEqual(self.enviar(corpo).status_code, 200)
        self.assertEqual(self.recebidas(), [
            (NUMERO, 'wamid.1', None, TELEFONE, 'Olá!', HORARIO_WHATSAPP),
            (NUMERO, 'wamid.2', None, TELEFONE, 'Tem pastilha?', HORARIO_WHATSAPP),
        ])

    def test_percorre_todas_as_entradas_e_mudancas_do_lote(self):
        evento = json.loads(self.corpo([self.mensagem('wamid.1', 'Primeira')]))
        outro_evento = json.loads(self.corpo([self.mensagem('wamid.2', 'Segunda')]))
        terceira = json.loads(self.corpo([self.mensagem('wamid.3', 'Terceira')]))
        evento['entry'][0]['changes'].extend(outro_evento['entry'][0]['changes'])
        evento['entry'].extend(terceira['entry'])
        self.assertEqual(self.enviar(json.dumps(evento).encode()).status_code, 200)
        self.assertEqual([linha[1] for linha in self.recebidas()], ['wamid.1', 'wamid.2', 'wamid.3'])

    def test_ignora_status_e_tipo_sem_suporte_mesmo_em_lote_com_texto(self):
        corpo = self.corpo([
            {'id': 'wamid.audio', 'type': 'audio'}, self.mensagem('wamid.texto', 'Tem pastilha?'),
        ], statuses=[{'id': 'wamid.saida', 'status': 'delivered'}])
        self.assertEqual(self.enviar(corpo).status_code, 200)
        self.assertEqual([linha[1] for linha in self.recebidas()], ['wamid.texto'])

    def test_ignora_conta_e_numero_indevidos_sem_gravar(self):
        corpo = self.corpo([self.mensagem('wamid.1', 'Olá!')])
        for identificador in (CONFIGURACAO['WHATSAPP_WABA_ID'], NUMERO):
            with self.subTest(identificador=identificador):
                corpo_alheio = corpo.replace(identificador.encode(), b'900000000000001')
                self.assertEqual(self.enviar(corpo_alheio).status_code, 200)
                self.assertEqual(self.recebidas(), [])

    def test_lote_misto_grava_apenas_as_mensagens_da_conta_e_do_numero_configurados(self):
        evento = json.loads(self.corpo([self.mensagem('wamid.certo', 'Olá!')]))
        conta_alheia = json.loads(self.corpo([self.mensagem('wamid.conta', 'Outra conta')]))
        conta_alheia['entry'][0]['id'] = '900000000000001'
        numero_alheio = json.loads(self.corpo([self.mensagem('wamid.numero', 'Outro número')],
                                             metadata={'phone_number_id': '900000000000002'}))
        evento['entry'][0]['changes'].extend(numero_alheio['entry'][0]['changes'])
        evento['entry'].extend(conta_alheia['entry'])
        self.assertEqual(self.enviar(json.dumps(evento).encode()).status_code, 200)
        self.assertEqual([linha[1] for linha in self.recebidas()], ['wamid.certo'])

    def test_rejeita_estrutura_invalida_do_evento_sem_gravar(self):
        for invalido in (b'{', b'[]', b'{"object":"whatsapp_business_account","entry":null}'):
            with self.subTest(corpo=invalido):
                self.assertEqual(self.enviar(invalido).status_code, 400)
                self.assertEqual(self.recebidas(), [])

    def test_textos_invalidos_nao_impedem_os_validos_do_lote(self):
        evento = json.loads(self.corpo([self.mensagem('wamid.certo', 'Olá!'), {'type': 'text', 'text': {}}]))
        evento['entry'][0]['changes'][0]['value']['messages'].append(self.mensagem('wamid.unicode', '\ud800'))
        self.assertEqual(self.enviar(json.dumps(evento, ensure_ascii=True).encode()).status_code, 200)
        self.assertEqual([linha[1] for linha in self.recebidas()], ['wamid.certo'])

    def test_persiste_bsuid_sem_telefone(self):
        bsuid = 'BR.13491208655302741918'
        corpo = self.corpo([self.mensagem('wamid.bsuid', 'Olá!', from_user_id=bsuid)])
        self.assertEqual(self.enviar(corpo).status_code, 200)
        self.assertEqual(self.recebidas(), [(NUMERO, 'wamid.bsuid', bsuid, None, 'Olá!', HORARIO_WHATSAPP)])

    def test_reentrega_preserva_o_primeiro_registro(self):
        corpo = self.corpo([self.mensagem('wamid.1', 'Original')])
        outra_versao = self.corpo([self.mensagem('wamid.1', 'Alterada')])
        for entrega in (corpo, corpo, outra_versao):
            self.assertEqual(self.enviar(entrega).status_code, 200)
        self.assertEqual(self.recebidas(), [(NUMERO, 'wamid.1', None, TELEFONE, 'Original', HORARIO_WHATSAPP)])

    def test_entregas_simultaneas_gravam_uma_unica_mensagem(self):
        corpo = self.corpo([self.mensagem('wamid.1', 'Repetida')])
        simultaneas = Barrier(6, timeout=5)

        def receber():
            client = self.modulo.app.test_client()
            simultaneas.wait()
            return self.enviar(corpo, client=client).status_code

        with ThreadPoolExecutor(max_workers=6) as executor:
            resultados = [executor.submit(receber) for _ in range(6)]
            self.assertEqual([resultado.result() for resultado in resultados], [200] * 6)
        self.assertEqual(len(self.recebidas()), 1)

    def test_falha_de_gravacao_reverte_lote_e_permite_reentrega(self):
        corpo = self.corpo([self.mensagem('wamid.1', 'Primeira'), self.mensagem('wamid.2', 'Segunda')])
        with contextlib.closing(self.modulo.conectar()) as conn, conn:
            conn.execute('''CREATE TRIGGER falha_na_segunda_mensagem BEFORE INSERT ON whatsapp_mensagens_recebidas
                WHEN NEW.mensagem_id = 'wamid.2' BEGIN SELECT RAISE(ABORT, 'falha de teste'); END''')
            with self.assertLogs(self.modulo.app.logger, level='WARNING'):
                self.assertEqual(self.enviar(corpo).status_code, 503)
            self.assertEqual(self.recebidas(), [])
            conn.execute('DROP TRIGGER falha_na_segunda_mensagem')
        self.assertEqual(self.enviar(corpo).status_code, 200)
        self.assertEqual(len(self.recebidas()), 2)

    def test_webhook_com_cookie_do_erp_nao_altera_pedidos_reservas_ou_estoque(self):
        with contextlib.closing(self.modulo.conectar()) as conn:
            self.configurar_operadores(conn, 'responsavel')
            c = conn.cursor()
            with conn:
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT INTO produtos(id,nome,preco,quantidade) VALUES (?,?,?,?)',
                          ('pastilha', 'Pastilha de teste', 10, 5))
                pedido_id = criar_pedido(c, 'Cliente de teste', [('pastilha', 2)], 'operador')
                c.execute('UPDATE pedidos SET criado_em=? WHERE id=?', ('2000-01-01 00:00', pedido_id))

            def estado_erp():
                return (c.execute('SELECT * FROM pedidos').fetchall(),
                        c.execute('SELECT * FROM pedido_itens').fetchall(),
                        c.execute('SELECT * FROM produtos').fetchall(),
                        c.execute('SELECT * FROM movimentacoes').fetchall(),
                        reservado(c, 'pastilha'))

            antes = estado_erp()
            self.assertEqual(antes[-1], 2)
            with self.client.session_transaction() as sessao:
                sessao['user'] = 'operador'
                sessao['instancia_login'] = self.modulo.app.config['INSTANCIA_LOGIN']

            corpo = self.corpo([self.mensagem('wamid.compra', 'Reserve 3 pastilhas')])
            with patch('models.assistente.chamar_ollama') as ollama:
                self.assertEqual(self.enviar(corpo).status_code, 200)
            ollama.assert_not_called()
            self.assertEqual(estado_erp(), antes)
            self.assertEqual(c.execute('SELECT usuario FROM atendimentos').fetchall(), [('responsavel',)])
            self.assertEqual(len(self.recebidas()), 1)
