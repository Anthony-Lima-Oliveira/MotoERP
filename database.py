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
# O preço antigo é o de venda. O custo fica vazio até ser informado.
MIGRACOES_COLUNAS = {
    ('produtos', 'custo'): 'REAL',
    ('produtos', 'estoque_minimo'): 'INTEGER NOT NULL DEFAULT 5',
    ('produtos', 'categoria'): 'TEXT',
    ('movimentacoes', 'usuario'): 'TEXT',
    ('whatsapp_mensagens_recebidas', 'atendimento_id'): 'TEXT REFERENCES whatsapp_conversas(atendimento_id)',
}
# A migração de modo pertence a criar_tabelas_atendimento.
COLUNAS_MIGRAVEIS = MIGRACOES_COLUNAS.keys() | {('atendimentos', 'modo')}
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


def _pendencia_objetos(objetos):
    # Gatilhos têm um espaço de nomes separado de tabelas, índices e visões.
    gerais = {nome.lower() for tipo, nome in objetos if tipo != 'trigger'}
    gatilhos = {nome.lower() for tipo, nome in objetos if tipo == 'trigger'}
    pendencia = None
    for tipo, nomes in (('table', COLUNAS), ('index', INDICES), ('trigger', ('notificar_novo_pedido',))):
        ocupados = gatilhos if tipo == 'trigger' else gerais
        for nome in nomes:
            if (tipo, nome) in objetos:
                continue
            if nome in ocupados:
                raise ValueError(f'Estrutura incompatível. O nome {nome} já está em uso. Verifique o esquema.')
            pendencia = pendencia or nome
    return pendencia


def _pendencia(conn):
    objetos = set(conn.execute('SELECT type, name FROM sqlite_schema'))
    pendencia = _pendencia_objetos(objetos)
    colunas_atuais = {}
    for tabela, colunas in COLUNAS.items():
        if ('table', tabela) not in objetos:
            continue
        definicoes = conn.execute('SELECT name, hidden FROM pragma_table_xinfo(?)', (tabela,)).fetchall()
        presentes = [nome for nome, oculta in definicoes if not oculta]
        colunas_atuais[tabela] = presentes
        esperadas = colunas.split()
        ausentes = [nome for nome in esperadas if nome not in presentes]
        incompativeis = [nome for nome in ausentes if (tabela, nome) not in COLUNAS_MIGRAVEIS]
        if incompativeis:
            nomes = ', '.join(incompativeis)
            raise ValueError(f'Estrutura incompatível em {tabela}. Colunas obrigatórias ausentes: {nomes}. '
                             'Verifique o esquema e o backup.')
        if ausentes:
            # ADD COLUMN também conflita com colunas geradas ou com outra capitalização.
            ocupadas = {nome.lower() for nome, _ in definicoes}
            for nome in ausentes:
                if nome in ocupadas:
                    raise ValueError(f'Estrutura incompatível em {tabela}. O nome da coluna {nome} '
                                     'já está em uso. Verifique o esquema.')
            pendencia = pendencia or tabela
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
    violacao = conn.execute('PRAGMA foreign_key_check').fetchone()
    if violacao:
        filha, _, pai, _ = violacao
        raise ValueError(f'Falha de integridade referencial em {filha} para {pai}. '
                         'Verifique os registros órfãos em uma cópia do banco.')
    return pendencia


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

    criar_tabelas_pedidos(cursor)
    criar_tabelas_vendas(cursor)
    criar_tabelas_atendimento(cursor)
    criar_tabelas_whatsapp(cursor)
    for (tabela, coluna), definicao in MIGRACOES_COLUNAS.items():
        adicionar_coluna(cursor, tabela, coluna, definicao)
    cursor.execute("""CREATE INDEX IF NOT EXISTS idx_whatsapp_atendimento
                      ON whatsapp_mensagens_recebidas(atendimento_id)""")
    cursor.execute("CREATE TABLE IF NOT EXISTS assistente_confirmacoes (token TEXT PRIMARY KEY, pedido_id INTEGER NOT NULL REFERENCES pedidos(id))")
    cursor.execute("CREATE TABLE IF NOT EXISTS assistente_conversas (id TEXT PRIMARY KEY, usuario TEXT NOT NULL, versao INTEGER NOT NULL, estado TEXT NOT NULL)")
    criar_tabelas_notificacoes(cursor)
