"""Fluxo de Pedidos pelo cliente HTTP do Flask."""
import os
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit

from database import conectar, criar_tabelas


class PedidosTest(unittest.TestCase):
    def setUp(self):
        if not os.environ.get('MOTOERP_SQLITE_TEST_ROOT'):
            self.skipTest('Execute pelo isolamento_sqlite.py.')
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        anterior = Path.cwd()
        os.chdir(pasta.name)
        self.addCleanup(os.chdir, anterior)
        criar_tabelas()
        self.db = conectar()
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute(
                'INSERT INTO produtos (id, nome, preco, quantidade) VALUES (?, ?, ?, ?)',
                ('pastilha', 'Pastilha', 35.50, 10),
            )

        from app import app

        self.client = app.test_client()
        with self.client.session_transaction() as sessao:
            sessao.update(user='operador', tipo='operador', pedido_csrf='csrf-pedidos',
                          instancia_login=app.config['INSTANCIA_LOGIN'])

    def reservar(self, quantidades, csrf='csrf-pedidos'):
        return self.client.post('/pedidos?status=abertos', data={
            'csrf': csrf, 'acao': 'criar', 'cliente': 'Cliente do balcão',
            'produto_id': ['pastilha'] * len(quantidades), 'quantidade': quantidades,
        })

    def acao(self, numero, acao, filtro='abertos'):
        return self.client.post(f'/pedidos?status={filtro}', data={
            'csrf': 'csrf-pedidos', 'acao': acao, 'pedido_id': numero,
        })

    def estoque(self):
        return self.db.execute('SELECT quantidade FROM produtos WHERE id=?', ('pastilha',)).fetchone()[0]

    def test_reserva_agrupa_itens_e_preserva_atalho_do_painel(self):
        self.assertEqual(self.reservar(['3'], csrf='incorreto').status_code, 403)
        resposta = self.reservar(['2', '3'])
        self.assertEqual(resposta.status_code, 302)
        self.assertEqual(resposta.location, '/pedidos?status=abertos#pedido-1')
        html = self.client.get(resposta.location).get_data(as_text=True)
        self.assertIn('id="lista-pedidos"', html)
        self.assertIn('id="pedido-1"', html)
        self.assertIn('Vence em', html)
        self.assertIn('5 un. × R$ 35,50', html)
        self.assertIn('R$ 177,50', html)
        self.assertEqual(self.estoque(), 10)

    def test_estoque_insuficiente_reabre_formulario_com_as_linhas(self):
        resposta = self.reservar(['6', '5'])
        html = resposta.get_data(as_text=True)
        self.assertEqual(resposta.status_code, 422)
        self.assertIn('id="novo-pedido" open', html)
        self.assertIn('Apenas 10 un. disponíveis de Pastilha.', html)
        self.assertIn('value="Cliente do balcão"', html)
        self.assertIn('value="6"', html)
        self.assertIn('value="5"', html)
        self.assertNotIn('id="pedido-1"', html)
        self.assertEqual(self.estoque(), 10)

    def test_cancelamento_libera_saldo_sem_atribuir_expiracao(self):
        self.assertEqual(self.reservar(['10']).status_code, 302)
        resposta = self.acao(1, 'cancelado')
        self.assertEqual(resposta.location, '/pedidos#pedido-1')
        self.assertNotIn('id="pedido-1"', self.client.get('/pedidos?status=abertos').get_data(as_text=True))
        cancelados = self.client.get('/pedidos?status=cancelado').get_data(as_text=True)
        self.assertIn('id="pedido-1"', cancelados)
        self.assertNotIn('reserva expirada', cancelados)
        self.assertIn('>Cancelado</span>', cancelados)
        self.assertEqual(self.estoque(), 10)
        self.assertEqual(self.reservar(['10']).status_code, 302)

    def test_transicoes_e_finalizacao_com_baixa_unica(self):
        self.assertEqual(self.reservar(['4']).status_code, 302)
        invalida = self.acao(1, 'finalizado')
        html = self.client.get(invalida.location).get_data(as_text=True)
        self.assertIn('transição inválida', html)
        self.assertEqual(self.estoque(), 10)

        separacao = urlsplit(self.acao(1, 'separando', 'reservado').location)
        self.assertEqual((separacao.path, separacao.query, separacao.fragment), ('/pedidos', '', 'pedido-1'))
        self.assertEqual(self.acao(1, 'pronto').location, '/pedidos?status=abertos#pedido-1')
        self.assertEqual(self.estoque(), 10)
        self.assertEqual(self.acao(1, 'finalizado', 'pronto').location, '/pedidos#pedido-1')

        repetida = self.acao(1, 'finalizado')
        self.assertIn('transição inválida', self.client.get(repetida.location).get_data(as_text=True))
        self.assertEqual(self.estoque(), 6)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM movimentacoes').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM vendas WHERE pedido_id=1').fetchone()[0], 1)
        historico = self.client.get('/pedidos?status=finalizado').get_data(as_text=True)
        self.assertIn('id="pedido-1"', historico)
        self.assertNotIn('name="pedido_id"', historico)
