"""Expiração de reservas: prazos, estoque, transições e integração HTTP."""
import contextlib
import importlib
import io
import os
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database import conectar, criar_tabelas
from models.pedido import (
    RESPONSAVEL_EXPIRACAO, criar_pedido, expirar_reservas,
    mudar_status, reservado, reservas_por_produto,
)

try:
    import flask
    TEM_FLASK = True
except ImportError:
    TEM_FLASK = False


class ExpiracaoReservasTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        atual = os.getcwd()
        os.chdir(pasta.name)
        self.addCleanup(os.chdir, atual)
        criar_tabelas()
        self.db = conectar()
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute(
                'INSERT INTO produtos (id,nome,preco,quantidade,custo) VALUES (?,?,?,?,?)',
                ('pastilha', 'Pastilha', 35, 10, 20),
            )

    def pedido(self, quantidade, criado_em=None, status='reservado'):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            numero = criar_pedido(self.db.cursor(), 'Cliente', [('pastilha', quantidade)], 'admin')
            if status in ('separando', 'pronto'):
                mudar_status(self.db.cursor(), numero, 'separando', 'admin', None)
            if status == 'pronto':
                mudar_status(self.db.cursor(), numero, 'pronto', 'admin', None)
            if status == 'cancelado':
                mudar_status(self.db.cursor(), numero, 'cancelado', 'admin', None)
            if criado_em is not None:
                self.db.execute('UPDATE pedidos SET criado_em=? WHERE id=?',
                                (criado_em.strftime('%Y-%m-%d %H:%M'), numero))
        return numero

    def informacoes(self, numero):
        return self.db.execute('SELECT status,criado_em,atualizado_em,atualizado_por FROM pedidos WHERE id=?',
                               (numero,)).fetchone()

    def test_24_horas_e_limite_exato(self):
        agora = datetime(2026, 12, 4, 12, 30)
        expirado = self.pedido(2, agora - timedelta(hours=24))
        valido = self.pedido(3, agora - timedelta(hours=24) + timedelta(minutes=1))
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.assertEqual(expirar_reservas(self.db.cursor(), agora), 1)
        self.assertEqual(self.informacoes(expirado)[0], 'cancelado')
        self.assertEqual(self.informacoes(valido)[0], 'reservado')
        self.assertEqual(reservado(self.db.cursor(), 'pastilha'), 3)

    def test_so_reservado_expira_e_separacao_pronto_ficam_intactos(self):
        agora = datetime(2026, 12, 4, 12, 30)
        antigo = agora - timedelta(days=2)
        vencido = self.pedido(2, antigo)
        separando = self.pedido(3, antigo, 'separando')
        pronto = self.pedido(2, antigo, 'pronto')
        cancelado = self.pedido(1, antigo, 'cancelado')
        with self.db:
            self.assertEqual(expirar_reservas(self.db.cursor(), agora), 1)
        self.assertEqual([self.informacoes(i)[0] for i in (vencido, separando, pronto, cancelado)],
                         ['cancelado', 'separando', 'pronto', 'cancelado'])
        self.assertEqual(reservas_por_produto(self.db.cursor()), {'pastilha': 5})
        self.assertEqual(self.db.execute("SELECT quantidade FROM produtos WHERE id='pastilha'").fetchone()[0], 10)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM movimentacoes').fetchone()[0], 0)

    def test_motivo_carimbo_idempotencia_e_sem_movimentacao(self):
        agora = datetime(2026, 12, 4, 12, 30)
        numero = self.pedido(3, agora - timedelta(days=3))
        with self.db:
            self.assertEqual(expirar_reservas(self.db.cursor(), agora), 1)
        status, criado, atualizado, por = self.informacoes(numero)
        self.assertEqual((status, atualizado, por), ('cancelado', '2026-12-04 12:30', RESPONSAVEL_EXPIRACAO))
        with self.db:
            self.assertEqual(expirar_reservas(self.db.cursor(), agora + timedelta(days=1)), 0)
        self.assertEqual(self.informacoes(numero), (status, criado, atualizado, por))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM movimentacoes').fetchone()[0], 0)

    def test_cancelado_nao_pode_ir_para_separacao_e_estoque_e_liberado(self):
        agora = datetime(2026, 12, 4, 12, 30)
        numero = self.pedido(10, agora - timedelta(days=2))
        self.assertEqual(reservado(self.db.cursor(), 'pastilha'), 10)
        with self.db:
            expirar_reservas(self.db.cursor(), agora)
        self.assertEqual(reservado(self.db.cursor(), 'pastilha'), 0)
        with self.assertRaises(ValueError):
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                mudar_status(self.db.cursor(), numero, 'separando', 'admin', None)
        self.pedido(10)
        self.assertEqual(reservado(self.db.cursor(), 'pastilha'), 10)
        self.assertEqual(self.db.execute("SELECT quantidade FROM produtos WHERE id='pastilha'").fetchone()[0], 10)

    def test_template_exibe_motivo_e_prazo(self):
        from jinja2 import Environment, FileSystemLoader, select_autoescape
        env = Environment(loader=FileSystemLoader(str(ROOT / 'templates')), autoescape=select_autoescape())
        env.globals.update(url_for=lambda *a, **k: '#', csrf_token=lambda: 'csrf',
                           session={'user': 'admin', 'tipo': 'admin'},
                           request=type('R', (), {'path': '/pedidos'})(),
                           get_flashed_messages=lambda **k: [])
        env.filters.update(data_br=lambda v: v, real=lambda v: str(v))
        pedido = (7, 'Cliente', 'cancelado', '2026-12-02 12:30', 'admin', RESPONSAVEL_EXPIRACAO, '2026-12-03 12:30')
        html = env.get_template('pedidos.html').render(
            produtos=[], pedidos=[pedido], itens={7: [('Pastilha', 1, 3500)]},
            transicoes={}, csrf='token', responsavel_expiracao=RESPONSAVEL_EXPIRACAO)
        self.assertIn('Cancelado (reserva expirada)', html)
        self.assertIn('Cancelado automaticamente em 2026-12-03 12:30', html)
        self.assertIn('Reservas não iniciadas vencem após 24 horas.', html)
        self.assertNotIn('Iniciar separação', html)

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: integração HTTP não executada')
    def test_ao_acessar_erp_expira_e_mostra_motivo(self):
        numero = self.pedido(8, datetime.now() - timedelta(days=2))
        with patch.dict(os.environ, {'MOTOERP_SECRET_KEY': 'teste-local-nao-usar-em-producao'}), contextlib.redirect_stdout(io.StringIO()):
            app = importlib.import_module('app').app
        app.config['TESTING'] = True
        client = app.test_client()
        self.assertEqual(client.get('/pedidos').status_code, 302)
        self.assertEqual(self.informacoes(numero)[0], 'reservado')
        with client.session_transaction() as sess:
            sess.update(user='admin', tipo='admin', instancia_login=app.config['INSTANCIA_LOGIN'])
        pagina = client.get('/pedidos')
        self.assertEqual(pagina.status_code, 200)
        self.assertIn('Cancelado (reserva expirada)', pagina.get_data(as_text=True))
        self.assertEqual(self.informacoes(numero)[0], 'cancelado')
        self.assertEqual(self.db.execute("SELECT quantidade FROM produtos WHERE id='pastilha'").fetchone()[0], 10)
        self.assertEqual(reservado(self.db.cursor(), 'pastilha'), 0)

    @unittest.skipUnless(TEM_FLASK, 'Flask indisponível: integração HTTP não executada')
    def test_post_nao_reanima_pedido_vencido(self):
        numero = self.pedido(4, datetime.now() - timedelta(days=2))
        with patch.dict(os.environ, {'MOTOERP_SECRET_KEY': 'teste-local-nao-usar-em-producao'}), contextlib.redirect_stdout(io.StringIO()):
            app = importlib.import_module('app').app
        app.config['TESTING'] = True
        client = app.test_client()
        with client.session_transaction() as sess:
            sess.update(user='admin', tipo='admin', pedido_csrf='token-pedido', instancia_login=app.config['INSTANCIA_LOGIN'])
        resposta = client.post('/pedidos', data={'csrf': 'token-pedido', 'pedido_id': str(numero), 'acao': 'separando'})
        self.assertEqual(resposta.status_code, 302)
        self.assertEqual(self.informacoes(numero)[0], 'cancelado')
        self.assertEqual(reservado(self.db.cursor(), 'pastilha'), 0)


if __name__ == '__main__':
    unittest.main()
