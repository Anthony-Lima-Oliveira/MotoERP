from contextlib import closing, contextmanager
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
# Tabela de origem -> (coluna, tabela referenciada, coluna referenciada).
CHAVES_ESTRANGEIRAS = {
    'movimentacoes': ('produto_id', 'produtos', 'id'),
    'pedido_itens': ('pedido_id', 'pedidos', 'id'),
    'vendas': ('pedido_id', 'pedidos', 'id'),
    'venda_itens': ('venda_id', 'vendas', 'id'),
    'whatsapp_conversas': ('atendimento_id', 'atendimentos', 'id'),
    'whatsapp_mensagens_recebidas': ('atendimento_id', 'whatsapp_conversas', 'atendimento_id'),
    'assistente_confirmacoes': ('pedido_id', 'pedidos', 'id'),
    'notificacoes_pedido': ('pedido_id', 'pedidos', 'id'),
    'notificacoes_lidas': ('pedido_id', 'notificacoes_pedido', 'pedido_id'),
}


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


def _abrir(destino, *, uri=False):
    conn = sqlite3.connect(destino, uri=uri)
    try:
        # O SQLite ignora a mudança se já houver uma transação aberta.
        conn.execute('PRAGMA foreign_keys = ON')
        if conn.execute('PRAGMA foreign_keys').fetchone() != (1,):
            raise sqlite3.OperationalError('Não foi possível ativar as chaves estrangeiras do SQLite.')
        return conn
    except BaseException:
        conn.close()
        raise


def conectar(destino=None):
    """A operação normal nunca cria um arquivo de banco ausente."""
    caminho = destino if destino is not None else caminho_banco()
    return _abrir(caminho.as_uri() + '?mode=rw', uri=True)


def _destino_inicial():
    caminho = caminho_banco()
    # Nunca tentar recuperar um journal durante a inicialização.
    for sufixo in ('-wal', '-shm', '-journal'):
        auxiliar = Path(str(caminho) + sufixo)
        if auxiliar.exists() and auxiliar.stat().st_size:
            raise sqlite3.OperationalError('Banco em uso ou com recuperação pendente. '
                                           'Feche as outras instâncias e verifique o banco.')
    return caminho


def _verificar_modo(conn):
    if conn.execute('PRAGMA main.journal_mode').fetchone() == ('wal',):
        raise sqlite3.OperationalError('Banco em modo WAL. Verifique o banco antes de iniciar ou preparar.')


@contextmanager
def _leitura_inicial(caminho):
    with closing(_abrir(caminho.as_uri() + '?mode=ro', uri=True)) as conn:
        # Mantém o bloqueio de leitura até fechar. Em WAL o SQLite precisa
        # obter acesso exclusivo antes de abrir o log, sem usar memória compartilhada.
        if conn.execute('PRAGMA main.locking_mode=EXCLUSIVE').fetchone() != ('exclusive',):
            raise sqlite3.OperationalError('Não foi possível proteger a leitura inicial do SQLite.')
        conn.execute('BEGIN')
        try:
            _verificar_modo(conn)
        except sqlite3.OperationalError as erro:
            if getattr(erro, 'sqlite_errorcode', None) == sqlite3.SQLITE_IOERR_LOCK:
                raise sqlite3.OperationalError('Não foi possível bloquear o banco para leitura. '
                                               'Verifique se está em uso ou em modo WAL.') from erro
            raise
        yield conn


def validar_banco(*, exigir_usuarios=True):
    caminho = _destino_inicial()
    if not caminho.is_file():
        raise BancoNaoPreparado(f'Banco não encontrado em {caminho}.')
    with _leitura_inicial(caminho) as conn:
        pendencia = _pendencia(conn)
        if pendencia:
            raise BancoNaoPreparado(f'Migração pendente em {pendencia}.')
        if exigir_usuarios and not conn.execute('SELECT 1 FROM usuarios LIMIT 1').fetchone():
            raise BancoNaoPreparado('Usuários iniciais ausentes.')
    return caminho


def _pendencia(conn):
    violacao = conn.execute('PRAGMA foreign_key_check').fetchone()
    if violacao:
        filha, _, pai, _ = violacao
        raise ValueError(f'Falha de integridade referencial em {filha} para {pai}. '
                         'Verifique os registros órfãos em uma cópia do banco.')
    objetos = set(conn.execute('SELECT type, name FROM sqlite_schema'))
    pendencia = None
    colunas_atuais = {}
    for tabela, colunas in COLUNAS.items():
        presentes = [r[1] for r in conn.execute(f'PRAGMA table_info({tabela})')]
        colunas_atuais[tabela] = presentes
        esperadas = colunas.split()
        if ('table', tabela) not in objetos or not set(esperadas).issubset(presentes):
            pendencia = pendencia or tabela
            continue
        # Os INSERTs sem lista de colunas dependem da ordem e da quantidade exatas.
        if tabela in ('pedido_itens', 'venda_itens', 'assistente_conversas') and presentes != esperadas:
            raise ValueError(f'Ordem ou quantidade de colunas incompatível em {tabela}. Verifique o esquema.')
    # Mesmo com migração pendente, uma tabela legada pode introduzir uma cascata.
    for tabela in sorted(nome for tipo, nome in objetos if tipo == 'table'):
        chave = CHAVES_ESTRANGEIRAS.get(tabela)
        # Uma coluna ainda ausente (ex.: atendimento_id na 5B.1) virá com sua FK.
        referencias = []
        if chave and chave[0] in colunas_atuais[tabela]:
            referencias.append((*chave, 'NO ACTION', 'NO ACTION'))
        encontradas = conn.execute('''SELECT "from", "table", "to", on_update, on_delete
                                      FROM pragma_foreign_key_list(?)''', (tabela,)).fetchall()
        if encontradas != referencias:
            raise ValueError(f'Chave estrangeira incompatível em {tabela}. Verifique o esquema e o backup.')
    if pendencia:
        return pendencia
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

    caminho = _destino_inicial()
    if caminho.is_file():
        with _leitura_inicial(caminho) as leitura:
            # Pendências são migráveis. Incompatibilidades interrompem antes do DDL.
            _pendencia(leitura)
    with closing(_abrir(caminho)) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        _verificar_modo(conn)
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
