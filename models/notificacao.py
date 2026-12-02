"""Eventos de novos pedidos e leitura independente por funcionário."""
from datetime import datetime


def criar_tabelas_notificacoes(c):
    c.execute('''CREATE TABLE IF NOT EXISTS notificacoes_pedido (
        pedido_id INTEGER PRIMARY KEY REFERENCES pedidos(id))''')
    c.execute('''CREATE TABLE IF NOT EXISTS notificacoes_lidas (
        usuario TEXT NOT NULL, pedido_id INTEGER NOT NULL REFERENCES notificacoes_pedido(pedido_id),
        lida_em TEXT NOT NULL, PRIMARY KEY(usuario, pedido_id))''')
    # Só novos pedidos: o gatilho participa da mesma transação da reserva.
    # Nenhuma notificação é criada para pedidos antigos durante a migração.
    c.execute('''CREATE TRIGGER IF NOT EXISTS notificar_novo_pedido
        AFTER INSERT ON pedidos WHEN NEW.status = 'reservado'
        BEGIN INSERT INTO notificacoes_pedido(pedido_id) VALUES (NEW.id); END''')


def consultar(c, usuario):
    """Chamar em uma transação de leitura para obter uma visão consistente."""
    total, ultimo = c.execute('''SELECT COUNT(CASE WHEN l.pedido_id IS NULL THEN 1 END),
        COALESCE(MAX(n.pedido_id), 0) FROM notificacoes_pedido n
        LEFT JOIN notificacoes_lidas l ON l.pedido_id=n.pedido_id AND l.usuario=?''', (usuario,)).fetchone()
    rows = c.execute('''SELECT p.id,p.cliente,p.status,p.criado_em,p.criado_por,
        l.pedido_id IS NULL AS nao_lida,
        EXISTS(SELECT 1 FROM assistente_confirmacoes a WHERE a.pedido_id=p.id),
        COALESCE((SELECT SUM(i.quantidade*i.preco_centavos) FROM pedido_itens i WHERE i.pedido_id=p.id),0)
        FROM notificacoes_pedido n JOIN pedidos p ON p.id=n.pedido_id
        LEFT JOIN notificacoes_lidas l ON l.pedido_id=n.pedido_id AND l.usuario=?
        ORDER BY nao_lida DESC,p.id DESC LIMIT 50''', (usuario,)).fetchall()
    return dict(nao_lidas=total, ultimo_id=ultimo, itens=[dict(
        pedido_id=pid, cliente=cliente, status=status, criado_em=data, criado_por=autor,
        nao_lida=bool(nova), origem='Assistente IA' if ia else 'Pedido manual', total_centavos=valor)
        for pid, cliente, status, data, autor, nova, ia, valor in rows])


def marcar_lida(c, usuario, pedido_id):
    """Idempotente; não altera o estado do pedido ou a leitura de outro usuário."""
    if not c.execute('SELECT 1 FROM notificacoes_pedido WHERE pedido_id=?', (pedido_id,)).fetchone():
        return False
    c.execute('''INSERT OR IGNORE INTO notificacoes_lidas(usuario,pedido_id,lida_em)
        VALUES (?,?,?)''', (usuario, pedido_id, datetime.now().isoformat(timespec='seconds')))
    return True
