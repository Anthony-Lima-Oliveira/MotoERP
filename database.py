from contextlib import closing
import os
from pathlib import Path
import sqlite3
from models.pedido import criar_tabelas_pedidos
from models.venda import criar_tabelas_vendas
from models.atendimento import criar_tabelas_atendimento
from models.notificacao import criar_tabelas_notificacoes
from models.whatsapp import criar_tabelas_whatsapp


BANCO_PADRAO = Path(__file__).resolve().with_name('erp.db')

# Requisitos das consultas e gravações, inclusive nos bancos já migrados.
COLUNAS = {
    'produtos': 'id nome preco quantidade custo estoque_minimo categoria',
    'movimentacoes': 'id produto_id tipo quantidade data usuario',
    'usuarios': 'usuario senha_hash tipo',
    'pedidos': 'id cliente status criado_em criado_por atualizado_em atualizado_por',
    'pedido_itens': 'pedido_id produto_id nome quantidade preco_centavos',
    'vendas': 'id pedido_id token origem cliente criado_em criado_por',
    'venda_itens': 'venda_id produto_id nome quantidade preco_centavos custo_centavos',
    'atendimentos': 'id usuario cliente versao estado proposta atualizado_em modo',
    'whatsapp_conversas': 'atendimento_id numero_id bsuid telefone',
    'whatsapp_mensagens_recebidas': 'numero_id mensagem_id bsuid telefone texto timestamp_whatsapp atendimento_id',
    'assistente_confirmacoes': 'token pedido_id',
    'assistente_conversas': 'id usuario versao estado',
    'notificacoes_pedido': 'pedido_id',
    'notificacoes_lidas': 'usuario pedido_id lida_em',
}
INDICES = {'idx_pedido_produto', 'idx_pedido_expiracao', 'idx_vendas_data',
           'idx_atendimento_usuario', 'idx_whatsapp_atendimento'}


class BancoNaoPreparado(RuntimeError):
    def __init__(self, motivo):
        super().__init__(f'{motivo} Após conferir o destino e o backup, execute: py app.py --preparar-banco')


def caminho_banco():
    caminho = Path(os.environ.get('MOTOERP_DB', BANCO_PADRAO))
    if not caminho.is_absolute():
        raise ValueError('MOTOERP_DB deve indicar um caminho absoluto.')
    caminho = caminho.resolve()
    raiz_teste = os.environ.get('MOTOERP_SQLITE_TEST_ROOT')
    if raiz_teste is not None:
        raiz = Path(raiz_teste)
        if (not raiz.is_absolute() or not caminho.is_relative_to(raiz.resolve(strict=True))
                or (caminho.exists() and caminho.stat().st_nlink != 1)):
            raise ValueError('O banco de teste deve ficar dentro da pasta temporária protegida.')
    return caminho


def conectar(destino=None):
    """A operação normal nunca cria um arquivo de banco ausente."""
    caminho = destino if destino is not None else caminho_banco()
    return sqlite3.connect(caminho.as_uri() + '?mode=rw', uri=True)


def _destino_inicial():
    caminho = caminho_banco()
    # A leitura imutável não cria arquivos auxiliares e não consulta o WAL.
    for sufixo in ('-wal', '-journal'):
        auxiliar = Path(str(caminho) + sufixo)
        if auxiliar.exists() and auxiliar.stat().st_size:
            raise sqlite3.OperationalError('Banco em uso ou com recuperação pendente. '
                                           'Feche as outras instâncias e verifique o banco.')
    return caminho


def validar_banco(*, exigir_usuarios=True):
    caminho = _destino_inicial()
    if not caminho.is_file():
        raise BancoNaoPreparado(f'Banco não encontrado em {caminho}.')
    with closing(sqlite3.connect(caminho.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        pendencia = _pendencia(conn)
        if pendencia:
            raise BancoNaoPreparado(f'Migração pendente em {pendencia}.')
        if exigir_usuarios and not conn.execute('SELECT 1 FROM usuarios LIMIT 1').fetchone():
            raise BancoNaoPreparado('Usuários iniciais ausentes.')
    return caminho


def _pendencia(conn):
    objetos = set(conn.execute('SELECT type, name FROM sqlite_schema'))
    for tabela, colunas in COLUNAS.items():
        presentes = [r[1] for r in conn.execute(f'PRAGMA table_info({tabela})')]
        esperadas = colunas.split()
        if ('table', tabela) not in objetos or not set(esperadas).issubset(presentes):
            return tabela
        # Os INSERTs sem lista de colunas dependem da ordem e da quantidade exatas.
        if tabela in ('pedido_itens', 'venda_itens', 'assistente_conversas') and presentes != esperadas:
            raise ValueError(f'Ordem ou quantidade de colunas incompatível em {tabela}. Verifique o esquema.')
    for indice in INDICES:
        if ('index', indice) not in objetos:
            return indice
    if ('trigger', 'notificar_novo_pedido') not in objetos:
        return 'notificar_novo_pedido'


def adicionar_coluna(cursor, tabela, coluna, definicao):
    """Adiciona uma coluna só se ela ainda não existir (não mexe nos dados)."""
    colunas = [c[1] for c in cursor.execute(f"PRAGMA table_info({tabela})")]
    if coluna not in colunas:
        cursor.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao}")


def criar_tabelas(*, com_usuarios=False):
    from seguranca import criar_tabela_usuarios, garantir_usuarios

    with closing(sqlite3.connect(_destino_inicial())) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        _criar_tabelas(conn.cursor())
        criar_tabela_usuarios(conn)
        pendencia = _pendencia(conn)
        if pendencia:
            raise ValueError(f'Estrutura incompatível em {pendencia}. Preparação cancelada.')
        if com_usuarios:
            return garantir_usuarios(conn)


def _criar_tabelas(cursor):
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS produtos (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    preco REAL NOT NULL,
    quantidade INTEGER NOT NULL,
    custo REAL,
    estoque_minimo INTEGER NOT NULL DEFAULT 5,
    categoria TEXT
    )
""")
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS movimentacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id TEXT NOT NULL,
    tipo TEXT NOT NULL,
    quantidade INTEGER NOT NULL,
    data TEXT NOT NULL,
    usuario TEXT,
    FOREIGN KEY (produto_id) REFERENCES produtos(id)
)
""")

    # Migrações: bancos criados em versões antigas ganham as colunas novas.
    # "preco" continua sendo o preço de VENDA. "custo" fica vazio (NULL)
    # nos produtos antigos até alguém informar.
    adicionar_coluna(cursor, "produtos", "custo", "REAL")
    adicionar_coluna(cursor, "produtos", "estoque_minimo", "INTEGER NOT NULL DEFAULT 5")
    adicionar_coluna(cursor, "produtos", "categoria", "TEXT")
    adicionar_coluna(cursor, "movimentacoes", "usuario", "TEXT")

    criar_tabelas_pedidos(cursor)
    criar_tabelas_vendas(cursor)
    criar_tabelas_atendimento(cursor)
    criar_tabelas_whatsapp(cursor)
    adicionar_coluna(cursor, "whatsapp_mensagens_recebidas", "atendimento_id",
                     "TEXT REFERENCES whatsapp_conversas(atendimento_id)")
    cursor.execute("""CREATE INDEX IF NOT EXISTS idx_whatsapp_atendimento
                      ON whatsapp_mensagens_recebidas(atendimento_id)""")
    cursor.execute("CREATE TABLE IF NOT EXISTS assistente_confirmacoes (token TEXT PRIMARY KEY, pedido_id INTEGER NOT NULL REFERENCES pedidos(id))")
    cursor.execute("CREATE TABLE IF NOT EXISTS assistente_conversas (id TEXT PRIMARY KEY, usuario TEXT NOT NULL, versao INTEGER NOT NULL, estado TEXT NOT NULL)")
    criar_tabelas_notificacoes(cursor)
