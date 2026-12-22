from flask import Flask, Response, render_template, request, redirect, session, flash, url_for, jsonify
from contextlib import closing
from functools import wraps
import hmac
import math
import json
from models.conversa import estado_novo, linhas_carrinho, responder
from models import atendimento as central
from models import notificacao
from models.whatsapp import extrair_mensagens, gravar_mensagens, vincular_pendentes
import secrets
import time
from models.assistente import catalogo, interpretar, centavos, ErroAssistente
from models.pedido import ATIVOS, reservado, reservas_por_produto, criar_pedido, mudar_status, TRANSICOES, expirar_reservas, RESPONSAVEL_EXPIRACAO, PRAZO_RESERVA_HORAS
import sqlite3
import unicodedata
from database import BancoNaoPreparado, caminho_banco, criar_tabelas, conectar as abrir_banco, validar_banco
from datetime import date, datetime, timedelta
import os
import seguranca
from models.venda import em_centavos, registrar_balcao, consultar_vendas, faturamento_diario, intervalo_periodo

app = Flask(__name__)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)


def integrar_whatsapp(conn, numero_id, mensagens=()):
    """Uma transação para a entrega e para a recuperação ao iniciar o ERP."""
    operador = os.environ.get('WHATSAPP_OPERADOR', '').strip()
    if not numero_id or not (mensagens or operador):
        return
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if mensagens:
            gravar_mensagens(conn, mensagens)
        vincular_pendentes(conn, numero_id, operador)


def inicializar():
    """Ponto de entrada operacional para o terminal e servidores WSGI."""
    app.config.pop('BANCO_VALIDADO', None)
    destino = validar_banco()
    app.secret_key = seguranca.chave_secreta()
    with closing(abrir_banco(destino)) as conn:
        integrar_whatsapp(conn, os.environ.get('WHATSAPP_PHONE_NUMBER_ID'))
    # Cada início invalida sessões anteriores, mesmo com a mesma chave persistente.
    app.config.update(INSTANCIA_LOGIN=secrets.token_urlsafe(32), BANCO_VALIDADO=destino)
    return app


def conectar():
    return abrir_banco(app.config['BANCO_VALIDADO'])


# Estoque mínimo sugerido ao cadastrar um produto novo.
# (Cada produto tem o seu próprio mínimo, que dá para mudar ao editar.)
ESTOQUE_MINIMO_PADRAO = 5

# Quantas movimentações a tela de histórico mostra no máximo.
LIMITE_HISTORICO = 300

# Colunas do produto, sempre nesta ordem:
#   0 id | 1 nome | 2 preço de venda | 3 quantidade | 4 custo | 5 estoque mínimo | 6 categoria
COLUNAS_PRODUTO = "id, nome, preco, quantidade, custo, estoque_minimo, categoria"

# ---------------- SEGURANÇA DAS REQUISIÇÕES ----------------
# O webhook verifica a assinatura da Meta; o login ainda não tem sessão.
# /pedidos e /assistente verificam o próprio token.
ROTAS_COM_CSRF_PROPRIO = {"pedidos", "assistente", "login", "webhook_whatsapp"}


def csrf_token():
    """Token da sessão, colocado em todo formulário que altera dados."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def validar_sessao_da_execucao():
    """Um login só vale na execução em que a senha foi conferida."""
    if 'BANCO_VALIDADO' not in app.config:
        return 'MotoERP não inicializado. Execute py app.py ou use app:inicializar() no WSGI.', 503
    if "user" in session and session.get("instancia_login") != app.config["INSTANCIA_LOGIN"]:
        session.clear()
    # As proteções das rotas e do CSRF continuam tratando a requisição sem login.
    return None


@app.before_request
def expirar_reservas_ao_acessar():
    # Revalida ao usar o ERP, inclusive depois de ele ficar desligado.
    if request.endpoint == 'webhook_whatsapp' or 'user' not in session:
        return None
    conn = conectar()
    try:
        with conn:
            expirar_reservas(conn.cursor())
    finally:
        conn.close()
    return None


@app.before_request
def verificar_csrf():
    if request.method != "POST" or request.endpoint in ROTAS_COM_CSRF_PROPRIO:
        return None
    enviado = request.form.get("csrf", "")
    if "user" not in session or not secrets.compare_digest(csrf_token().encode(), enviado.encode()):
        flash("Não foi possível confirmar a ação (a página pode ter expirado). Tente de novo.", "erro")
        return redirect("/home" if "user" in session else "/")
    return None


@app.after_request
def cabecalhos_de_seguranca(resposta):
    resposta.headers.setdefault("X-Content-Type-Options", "nosniff")
    resposta.headers.setdefault("X-Frame-Options", "DENY")
    resposta.headers.setdefault("Referrer-Policy", "same-origin")
    return resposta


# ---------------- FORMATAÇÃO ----------------
@app.template_filter("real")
def real(valor):
    """1234.5 -> R$ 1.234,50"""
    try:
        valor = float(valor)
    except (TypeError, ValueError):
        valor = 0.0
    texto = f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return "R$ " + texto


@app.template_filter("centavos_real")
def centavos_real(valor):
    """Formata valores inteiros sem conversão para float."""
    sinal = "-" if valor < 0 else ""
    reais, resto = divmod(abs(valor), 100)
    return f"R$ {sinal}" + f"{reais:,}".replace(",", ".") + f",{resto:02d}"


@app.template_filter("data_br")
def data_br(valor):
    """2026-06-11 19:08 -> 11/06/2026 19:08"""
    try:
        return datetime.strptime(valor, "%Y-%m-%d %H:%M").strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return valor or ""


@app.template_filter("margem")
def margem(preco, custo):
    """Margem de lucro sobre o preço de venda: (venda - custo) / venda. Ex.: 32%"""
    try:
        if custo is None or float(preco) <= 0:
            return "—"
        return f"{(float(preco) - float(custo)) / float(preco) * 100:.0f}%"
    except (TypeError, ValueError):
        return "—"


def sem_acento(texto):
    """'Óleo Pastilha' -> 'oleo pastilha' (para busca e ordenação)."""
    texto = unicodedata.normalize("NFD", str(texto or ""))
    return "".join(c for c in texto if not unicodedata.combining(c)).lower()


# ---------------- PROTEÇÃO DAS ROTAS ----------------
def login_required(f):
    """Só deixa entrar quem fez login."""
    @wraps(f)
    def decorada(*args, **kwargs):
        if "user" not in session:
            return redirect("/")
        return f(*args, **kwargs)
    return decorada


def admin_required(f):
    """Só deixa entrar o administrador."""
    @wraps(f)
    def decorada(*args, **kwargs):
        if "user" not in session:
            return redirect("/")
        if session.get("tipo") != "admin":
            flash("Apenas o administrador pode fazer isso.", "erro")
            return redirect("/produtos")
        return f(*args, **kwargs)
    return decorada


# ---------------- REGRAS DO ESTOQUE ----------------
class ErroEstoque(Exception):
    """Erro de regra do estoque, com uma mensagem pronta para mostrar na tela."""


def aplicar_movimentacao(cursor, produto_id, tipo, quantidade, usuario):
    """
    Único lugar do sistema que muda a quantidade de um produto.
    Atualiza o estoque e grava a movimentação no histórico.
    Devolve (nome, novo_estoque). Não faz commit: quem chama decide.
    Telas futuras (como vendas) devem usar esta função.
    """
    if tipo not in ("entrada", "saida"):
        raise ErroEstoque("Tipo de movimentação inválido.")

    if quantidade <= 0:
        raise ErroEstoque("A quantidade precisa ser maior que zero.")

    cursor.execute("SELECT nome, quantidade FROM produtos WHERE id=?", (produto_id,))
    produto = cursor.fetchone()

    if not produto:
        raise ErroEstoque("Produto não encontrado.")

    nome, estoque_atual = produto

    if tipo == "entrada":
        novo_estoque = estoque_atual + quantidade
    else:
        disponivel = estoque_atual - reservado(cursor, produto_id)
        if quantidade > disponivel:
            raise ErroEstoque(f"Só há {disponivel} un. de {nome} disponíveis (descontadas as reservas).")
        novo_estoque = estoque_atual - quantidade

    cursor.execute(
        "UPDATE produtos SET quantidade=? WHERE id=?",
        (novo_estoque, produto_id)
    )

    cursor.execute("""
        INSERT INTO movimentacoes (produto_id, tipo, quantidade, data, usuario)
        VALUES (?, ?, ?, ?, ?)
    """, (produto_id, tipo, quantidade, datetime.now().strftime("%Y-%m-%d %H:%M"), usuario))

    return nome, novo_estoque


def _numero(texto, nome_campo, inteiro=False):
    """Converte texto em número (aceita vírgula). Levanta ValueError com mensagem clara."""
    try:
        valor = int(texto) if inteiro else float(str(texto).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"{nome_campo} precisa ser um número.")
    if not inteiro and not math.isfinite(valor):
        raise ValueError(f"{nome_campo} precisa ser um número.")
    if valor < 0:
        raise ValueError(f"{nome_campo} não pode ser negativo.")
    return valor


def ler_dados_produto(form, cadastrando):
    """
    Lê e valida os campos do formulário de produto.
    Devolve um dicionário. Levanta ValueError com a mensagem do problema.
    """
    nome = form.get("nome", "").strip()
    if not nome:
        raise ValueError("Preencha o nome do produto.")

    categoria = form.get("categoria", "").strip()[:40] or None

    preco = _numero(form.get("preco", "").strip(), "O preço de venda")

    custo_txt = form.get("custo", "").strip()
    if custo_txt:
        custo = _numero(custo_txt, "O custo")
    elif cadastrando:
        raise ValueError("Informe o custo do produto.")
    else:
        custo = None

    minimo = _numero(form.get("estoque_minimo", "").strip(), "O estoque mínimo", inteiro=True)

    dados = {
        "nome": nome,
        "categoria": categoria,
        "preco": preco,
        "custo": custo,
        "estoque_minimo": minimo,
    }

    if cadastrando:
        dados["quantidade"] = _numero(form.get("quantidade", "").strip(), "A quantidade", inteiro=True)

    return dados


def avisar_se_preco_abaixo_do_custo(dados):
    if dados["custo"] is not None and dados["preco"] < dados["custo"]:
        flash(
            f"Atenção: o preço de venda ({real(dados['preco'])}) está abaixo do custo ({real(dados['custo'])}).",
            "alerta"
        )


# ---------------- LOGIN ----------------
@app.route("/", methods=["GET", "POST"])
def login():
    if "user" in session:
        return redirect("/home")

    erro = None

    if request.method == "POST":
        user = request.form.get("usuario", "").strip()
        senha = request.form.get("senha", "")

        ip = request.remote_addr or "?"
        espera = seguranca.segundos_de_bloqueio(ip, user)
        if espera:
            erro = f"Muitas tentativas erradas. Tente de novo em {math.ceil(espera / 60)} min."
            return render_template("login.html", erro=erro), 429

        conn = conectar()
        tipo = seguranca.conferir_login(conn, ip, user, senha)
        conn.close()

        if tipo:
            session.clear()  # começa uma sessão nova a cada login
            session.permanent = True
            session["user"] = user
            session["tipo"] = tipo
            session["instancia_login"] = app.config["INSTANCIA_LOGIN"]
            return redirect("/home")

        erro = "Usuário ou senha incorretos."

    return render_template("login.html", erro=erro)


@app.route("/home")
@login_required
def home():
    periodo = request.args.get("periodo", "semana")
    if periodo not in ("hoje", "semana", "mes"):
        periodo = "semana"
    hoje = datetime.now().date()
    inicio, fim = intervalo_periodo(periodo, hoje)

    conn = conectar()
    try:
        cursor = conn.cursor()
        cursor.execute("BEGIN")
        qtd_produtos, total_itens, valor_total, qtd_baixo = cursor.execute("""
            SELECT COUNT(*), COALESCE(SUM(quantidade), 0), COALESCE(SUM(preco * quantidade), 0),
                COUNT(CASE WHEN quantidade <= estoque_minimo THEN 1 END)
            FROM produtos
        """).fetchone()
        recentes = cursor.execute("""
            SELECT m.data, m.produto_id, p.nome, m.tipo, m.quantidade
            FROM movimentacoes m
            LEFT JOIN produtos p ON p.id = m.produto_id
            ORDER BY m.id DESC
            LIMIT 5
        """).fetchall()
        por_dia = faturamento_diario(cursor, inicio, fim)
        estados = dict(cursor.execute("SELECT status, COUNT(*) FROM pedidos GROUP BY status"))
    finally:
        conn.close()

    primeiro = date.fromisoformat(inicio)
    ultimo = max(hoje, date.fromisoformat(max(por_dia, default=inicio)))
    dias = []
    for deslocamento in range((ultimo - primeiro).days + 1):
        dia = primeiro + timedelta(days=deslocamento)
        faturamento, vendas = por_dia.get(dia.isoformat(), (0, 0))
        dias.append((dia, faturamento, vendas))

    return render_template(
        "home.html",
        qtd_produtos=qtd_produtos,
        total_itens=total_itens,
        valor_total=valor_total,
        qtd_baixo=qtd_baixo,
        recentes=recentes,
        periodo=periodo,
        dias=dias,
        faturamento_total=sum(valor for _, valor, _ in dias),
        vendas_total=sum(quantidade for _, _, quantidade in dias),
        pedidos_abertos={status: estados.get(status, 0) for status in ATIVOS},
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


# ---------------- PRODUTOS ----------------
def chave_id(produto):
    """Ordena IDs numéricos como números (2 antes de 10) e o resto como texto."""
    texto = str(produto[0])
    return (0, int(texto), "") if texto.isdigit() else (1, 0, sem_acento(texto))


ORDENS = {
    "id": chave_id,
    "nome": lambda p: sem_acento(p[1]),
    "preco": lambda p: p[2],
    "quantidade": lambda p: p[3],
}


@app.route("/produtos")
@login_required
def produtos():
    busca = request.args.get("q", "").strip()
    categoria = request.args.get("categoria", "")
    so_baixo = request.args.get("baixo") == "1"
    ordem = request.args.get("ordem", "nome")
    if ordem not in ORDENS:
        ordem = "nome"
    direcao = "desc" if request.args.get("dir") == "desc" else "asc"

    with closing(conectar()) as conn:
        conn.execute("BEGIN")
        todos = conn.execute(f"SELECT {COLUNAS_PRODUTO} FROM produtos").fetchall()
        reservas = reservas_por_produto(conn.cursor())

    categorias = sorted({p[6] for p in todos if p[6]}, key=sem_acento)

    lista = todos
    if busca:
        termo = sem_acento(busca)
        lista = [p for p in lista if termo in sem_acento(f"{p[1]} {p[0]} {p[6] or ''}")]
    if categoria == "__sem":
        lista = [p for p in lista if not p[6]]
    elif categoria:
        lista = [p for p in lista if p[6] == categoria]
    if so_baixo:
        lista = [p for p in lista if p[3] <= p[5]]

    lista = sorted(lista, key=ORDENS[ordem], reverse=(direcao == "desc"))

    return render_template(
        "produtos.html",
        produtos=lista,
        reservas=reservas,
        total=len(todos),
        categorias=categorias,
        busca=busca,
        categoria=categoria,
        so_baixo=so_baixo,
        ordem=ordem,
        direcao=direcao,
        tipo=session["tipo"],
        minimo_padrao=ESTOQUE_MINIMO_PADRAO
    )


@app.route("/add_produto", methods=["POST"])
@login_required
def add_produto():
    id = request.form.get("id", "").strip()

    if not id:
        flash("Preencha o ID do produto.", "erro")
        return redirect("/produtos")

    try:
        dados = ler_dados_produto(request.form, cadastrando=True)
    except ValueError as erro:
        flash(str(erro), "erro")
        return redirect("/produtos")

    try:
        with closing(conectar()) as conn, conn:
            conn.execute("""
                INSERT INTO produtos (id, nome, preco, quantidade, custo, estoque_minimo, categoria)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (id, dados["nome"], dados["preco"], dados["quantidade"],
                  dados["custo"], dados["estoque_minimo"], dados["categoria"]))
    except sqlite3.Error as erro:
        if getattr(erro, 'sqlite_errorcode', None) == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
            flash(f"Já existe um produto com o ID {id}.", "erro")
        else:
            flash("Não foi possível cadastrar o produto. Tente novamente.", "erro")
    else:
        flash("Produto adicionado com sucesso.", "ok")
        avisar_se_preco_abaixo_do_custo(dados)

    return redirect("/produtos")


@app.route("/produtos/<id>/editar", methods=["GET", "POST"])
@admin_required
def editar_produto(id):
    dados = None
    try:
        with closing(conectar()) as conn, conn:
            if request.method == "POST":
                conn.execute("BEGIN IMMEDIATE")
            produto = conn.execute(f"SELECT {COLUNAS_PRODUTO} FROM produtos WHERE id=?", (id,)).fetchone()
            if not produto:
                flash("Produto não encontrado.", "erro")
                return redirect("/produtos")
            if request.method == "POST":
                try:
                    dados = ler_dados_produto(request.form, cadastrando=False)
                except ValueError as erro:
                    flash(str(erro), "erro")
            if dados is None:
                em_reserva = reservado(conn.cursor(), id)
                linhas = conn.execute("SELECT DISTINCT categoria FROM produtos WHERE categoria IS NOT NULL")
                categorias = sorted((c[0] for c in linhas), key=sem_acento)
            else:
                conn.execute("""
                    UPDATE produtos SET nome=?, categoria=?, custo=?, preco=?, estoque_minimo=?
                    WHERE id=?
                """, (dados["nome"], dados["categoria"], dados["custo"],
                      dados["preco"], dados["estoque_minimo"], id))
    except sqlite3.Error:
        flash("Não foi possível atualizar o produto. Tente novamente.", "erro")
        return redirect("/produtos")

    if dados is None:
        return render_template("editar_produto.html", p=produto, form=request.form,
                               categorias=categorias, em_reserva=em_reserva)
    flash(f"Produto {dados['nome']} atualizado.", "ok")
    avisar_se_preco_abaixo_do_custo(dados)
    return redirect("/produtos")


@app.route("/delete_produto/<id>", methods=["POST"])
@admin_required
def delete_produto(id):
    try:
        with closing(conectar()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if reservado(conn.cursor(), id):
                raise ErroEstoque("Este produto possui reservas ativas e não pode ser excluído.")
            if not conn.execute("DELETE FROM produtos WHERE id=?", (id,)).rowcount:
                raise ErroEstoque("Produto não encontrado.")
    except ErroEstoque as erro:
        flash(str(erro), "erro")
    except sqlite3.Error as erro:
        if getattr(erro, 'sqlite_errorcode', None) == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
            flash("Este produto possui movimentações registradas e não pode ser excluído.", "erro")
        else:
            flash("Não foi possível excluir o produto. Tente novamente.", "erro")
    else:
        flash("Produto excluído.", "ok")
    return redirect("/produtos")


# ---------------- MOVIMENTAR ----------------
def voltar_para_movimentar(produto_id="", tipo=""):
    """Volta para a tela Movimentar mantendo o que a pessoa já tinha escolhido."""
    return redirect(url_for("movimentar", produto=produto_id, tipo=tipo))


@app.route("/movimentar", methods=["GET", "POST"])
@login_required
def movimentar():
    if request.method == "POST":
        produto_id = request.form.get("produto_id", "")
        tipo = request.form.get("tipo", "")

        if tipo not in ("entrada", "saida"):
            flash("Escolha se foi uma entrada ou uma saída.", "erro")
            return voltar_para_movimentar(produto_id)

        if not produto_id:
            flash("Escolha o produto.", "erro")
            return voltar_para_movimentar(tipo=tipo)

        try:
            quantidade = int(request.form.get("quantidade", ""))
        except ValueError:
            flash("Quantidade inválida.", "erro")
            return voltar_para_movimentar(produto_id, tipo)

        try:
            with closing(conectar()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                nome, novo_estoque = aplicar_movimentacao(
                    conn.cursor(), produto_id, tipo, quantidade, session["user"]
                )
        except ErroEstoque as erro:
            flash(str(erro), "erro")
            return voltar_para_movimentar(produto_id, tipo)
        except sqlite3.Error:
            flash("Não foi possível registrar a movimentação. Tente novamente.", "erro")
            return voltar_para_movimentar(produto_id, tipo)

        palavra = "Entrada" if tipo == "entrada" else "Saída"
        flash(f"{palavra} registrada: {quantidade} un. de {nome}. Estoque agora: {novo_estoque}.", "ok")
        return redirect("/movimentar")

    # ---- GET: mostra a tela ----
    produto_sel = request.args.get("produto", "")
    tipo_sel = request.args.get("tipo", "")
    if tipo_sel not in ("entrada", "saida"):
        tipo_sel = ""

    with closing(conectar()) as conn:
        conn.execute("BEGIN")
        linhas = conn.execute("SELECT id, nome, quantidade, estoque_minimo FROM produtos").fetchall()
        reservas = reservas_por_produto(conn.cursor())
        recentes = conn.execute("""
            SELECT m.data, m.produto_id, p.nome, m.tipo, m.quantidade
            FROM movimentacoes m
            LEFT JOIN produtos p ON p.id = m.produto_id
            ORDER BY m.id DESC
            LIMIT 5
        """).fetchall()

    # (id, nome, físico, mínimo, reservado): o disponível é físico − reservado
    lista_produtos = sorted(
        ((pid, nome, qtd, minimo, reservas.get(pid, 0)) for pid, nome, qtd, minimo in linhas),
        key=lambda p: sem_acento(p[1])
    )

    return render_template(
        "movimentar.html",
        lista_produtos=lista_produtos,
        produto_sel=produto_sel,
        tipo_sel=tipo_sel,
        recentes=recentes
    )


# ---------------- HISTÓRICO ----------------
@app.route("/historico")
@login_required
def historico():
    produto = request.args.get("produto", "")
    tipo = request.args.get("tipo", "")
    if tipo not in ("entrada", "saida"):
        tipo = ""

    sql = """
        SELECT m.data, m.produto_id, p.nome, m.tipo, m.quantidade, m.usuario
        FROM movimentacoes m
        LEFT JOIN produtos p ON p.id = m.produto_id
    """
    filtros = []
    params = []

    if produto:
        filtros.append("m.produto_id = ?")
        params.append(produto)
    if tipo:
        filtros.append("m.tipo = ?")
        params.append(tipo)

    if filtros:
        sql += " WHERE " + " AND ".join(filtros)

    sql += " ORDER BY m.id DESC LIMIT ?"
    params.append(LIMITE_HISTORICO)

    with closing(conectar()) as conn:
        conn.execute("BEGIN")
        movimentacoes = conn.execute(sql, params).fetchall()
        produtos = conn.execute("SELECT id, nome FROM produtos").fetchall()
    lista_produtos = sorted(produtos, key=lambda p: sem_acento(p[1]))

    return render_template(
        "historico.html",
        movimentacoes=movimentacoes,
        lista_produtos=lista_produtos,
        produto_filtro=produto,
        tipo_filtro=tipo,
        limite=LIMITE_HISTORICO
    )


# ---------------- RELATÓRIO ----------------
@app.route("/relatorio_estoque")
@login_required
def relatorio_estoque():
    with closing(conectar()) as conn:
        linhas = conn.execute(f"SELECT {COLUNAS_PRODUTO} FROM produtos").fetchall()
    produtos = sorted(linhas, key=lambda p: sem_acento(p[1]))

    total_itens = sum(p[3] for p in produtos)
    valor_venda = sum(p[2] * p[3] for p in produtos)

    # custo e lucro só contam produtos que têm o custo informado
    com_custo = [p for p in produtos if p[4] is not None]
    valor_custo = sum(p[4] * p[3] for p in com_custo)
    lucro_potencial = sum((p[2] - p[4]) * p[3] for p in com_custo)
    sem_custo = len(produtos) - len(com_custo)

    return render_template(
        "relatorio_estoque.html",
        produtos=produtos,
        total_itens=total_itens,
        valor_venda=valor_venda,
        valor_custo=valor_custo,
        lucro_potencial=lucro_potencial,
        sem_custo=sem_custo
    )



# ---------------- VENDAS ----------------
@app.route("/vendas", methods=["GET", "POST"])
@login_required
def vendas():
    periodo = request.args.get("periodo", "hoje")
    if periodo not in ("hoje", "semana", "mes"):
        periodo = "hoje"
    admin = session.get("tipo") == "admin"
    conn = conectar()
    try:
        c = conn.cursor()
        if request.method == "POST":
            try:
                ids = request.form.getlist("produto_id")
                qs = request.form.getlist("quantidade")
                precos = request.form.getlist("preco_visto")
                if len(ids) != len(qs) or len(ids) != len(precos):
                    raise ValueError("Itens inválidos.")
                itens = [(pid, int(qtd), int(preco)) for pid, qtd, preco in zip(ids, qs, precos)]
                c.execute("BEGIN IMMEDIATE")
                numero = registrar_balcao(c, request.form.get("cliente", ""), itens,
                    session["user"], request.form.get("venda_token", ""), aplicar_movimentacao)
                conn.commit()
                flash(f"Venda #{numero} registrada e estoque atualizado.", "ok")
            except (ValueError, ErroEstoque, sqlite3.Error) as erro:
                conn.rollback()
                flash(str(erro) if not isinstance(erro, sqlite3.Error) else
                    "Não foi possível gravar a venda. Tente novamente.", "erro")
            return redirect(url_for("vendas", periodo=periodo))

        c.execute("BEGIN")
        lista = c.execute("SELECT id,nome,preco,quantidade FROM produtos ORDER BY nome").fetchall()
        reservas = reservas_por_produto(c)
        produtos = []
        for pid, nome, preco, fisico in lista:
            try:
                produtos.append((pid, nome, em_centavos(preco), fisico-reservas.get(pid, 0)))
            except ValueError:
                # Um cadastro antigo inválido não impede a abertura da tela.
                continue
        inicio, fim = intervalo_periodo(periodo, datetime.now().date())
        resumo, historico = consultar_vendas(c, inicio, fim, admin)
        return render_template("vendas.html", produtos=produtos, periodo=periodo,
            admin=admin, resumo=resumo, vendas=historico, venda_token=secrets.token_urlsafe(32))
    finally:
        conn.close()


# ---------------- NOTIFICAÇÕES ----------------
@app.route('/api/notificacoes')
def notificacoes_lista():
    if 'user' not in session:
        return jsonify(erro='Sessão expirada.'), 401
    conn = conectar()
    try:
        conn.execute('BEGIN')
        dados = notificacao.consultar(conn.cursor(), session['user'])
        resposta = jsonify(dados)
        resposta.headers['Cache-Control'] = 'no-store'
        return resposta
    finally:
        conn.close()


@app.route('/api/notificacoes/<int:pedido_id>/ler', methods=['POST'])
@login_required
def notificacoes_ler(pedido_id):
    # O CSRF global protege esta rota, como os demais formulários POST.
    conn = conectar()
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if not notificacao.marcar_lida(conn.cursor(), session['user'], pedido_id):
                return jsonify(erro='Notificação não encontrada.'), 404
        return jsonify(ok=True)
    finally:
        conn.close()


# ---------------- PEDIDOS ----------------
@app.route("/pedidos", methods=["GET", "POST"])
@login_required
def pedidos():
    token = session.setdefault("pedido_csrf", secrets.token_urlsafe(32))
    filtro = request.args.get("status", "")
    if filtro == "abertos":
        estados = ATIVOS
    elif filtro in (*ATIVOS, "finalizado", "cancelado"):
        estados = (filtro,)
    else:
        filtro, estados = "", ()
    cliente = ""
    linhas_form = [("", "")]
    erro_criacao = ""
    resposta = 200
    conn = conectar()
    try:
        c = conn.cursor()
        if request.method == "POST":
            if not secrets.compare_digest(token.encode(), request.form.get("csrf", "").encode()):
                return "Requisição inválida", 403
            acao = request.form.get("acao", "")
            criando = acao == "criar"
            try:
                c.execute("BEGIN IMMEDIATE")
                if criando:
                    cliente = request.form.get("cliente", "")
                    ids = request.form.getlist("produto_id")
                    quantidades = request.form.getlist("quantidade")
                    linhas_form = list(zip(ids[:50], quantidades[:50])) or linhas_form
                    if len(ids) != len(quantidades):
                        raise ValueError("Itens inválidos.")
                    try:
                        itens = [(pid, int(q)) for pid, q in zip(ids, quantidades) if pid or q]
                    except ValueError:
                        raise ValueError("Informe uma quantidade inteira para cada produto.") from None
                    numero = criar_pedido(c, cliente, itens, session["user"])
                    destino = "reservado"
                    mensagem = f"Pedido #{numero} reservado."
                else:
                    numero = int(request.form.get("pedido_id", ""))
                    mudar_status(c, numero, acao, session["user"], aplicar_movimentacao)
                    destino = acao
                    mensagem = f"Pedido #{numero} atualizado."
                conn.commit()
                flash(mensagem, "ok")
                filtro_retorno = filtro if destino in estados else None
                return redirect(url_for("pedidos", status=filtro_retorno, _anchor=f"pedido-{numero}"))
            except (ValueError, ErroEstoque, sqlite3.Error) as erro:
                conn.rollback()
                falha_sqlite = isinstance(erro, sqlite3.Error)
                mensagem = "Não foi possível gravar o pedido. Tente novamente." if falha_sqlite else str(erro)
                if not criando:
                    flash(mensagem, "erro")
                    return redirect(url_for("pedidos", status=filtro or None))
                erro_criacao, resposta = mensagem, 503 if falha_sqlite else 422

        c.execute("BEGIN")
        saldos_reservados = reservas_por_produto(c)
        produtos = []
        for pid, nome, preco, qtd in c.execute("SELECT id,nome,preco,quantidade FROM produtos ORDER BY nome"):
            try:
                preco_centavos = em_centavos(preco)
            except ValueError:
                preco_centavos = None
            preco_exibido = centavos_real(preco_centavos) if preco_centavos is not None else real(preco)
            produtos.append((pid, nome, preco_exibido, qtd - saldos_reservados.get(pid, 0), preco_centavos))
        consulta = "SELECT id,cliente,status,criado_em,criado_por,atualizado_por,atualizado_em FROM pedidos"
        if estados:
            consulta += " WHERE status IN (" + ",".join("?" for _ in estados) + ")"
        consulta += " ORDER BY CASE WHEN status IN ('reservado','separando','pronto') THEN 0 ELSE 1 END, id DESC"
        lista = c.execute(consulta, estados).fetchall()
        itens = {p[0]: c.execute("SELECT nome,quantidade,preco_centavos FROM pedido_itens WHERE pedido_id=?", (p[0],)).fetchall() for p in lista}
        prazos = {}
        for numero, _, status, criado_em, *_ in lista:
            if status == "reservado":
                try:
                    prazo = datetime.strptime(criado_em, "%Y-%m-%d %H:%M") + timedelta(hours=PRAZO_RESERVA_HORAS)
                except (TypeError, ValueError, OverflowError):
                    continue
                prazos[numero] = prazo.strftime("%Y-%m-%d %H:%M")
        return render_template(
            "pedidos.html", produtos=produtos, pedidos=lista, itens=itens, transicoes=TRANSICOES,
            csrf=token, responsavel_expiracao=RESPONSAVEL_EXPIRACAO, filtro=filtro, prazos=prazos,
            cliente=cliente, linhas_form=linhas_form, erro_criacao=erro_criacao,
            prazo_horas=PRAZO_RESERVA_HORAS,
        ), resposta
    finally:
        conn.close()


# ---------------- ASSISTENTE IA (TESTE LOCAL) ----------------
@app.route('/assistente', methods=['GET','POST'])
@login_required
def assistente():
    token=session.setdefault('assistente_csrf',secrets.token_urlsafe(32))
    usuario=session['user']
    cid=session.setdefault('assistente_conversa',secrets.token_urlsafe(24))
    conn=conectar()
    try:
        conn.execute('INSERT OR IGNORE INTO assistente_conversas VALUES (?,?,0,?)',(cid,usuario,json.dumps(estado_novo())))
        conn.commit()
        row=conn.execute('SELECT versao,estado FROM assistente_conversas WHERE id=? AND usuario=?',(cid,usuario)).fetchone()
        if not row:
            session.pop('assistente_conversa',None)
            session.pop('assistente_proposta',None)
            return redirect(url_for('assistente'))
        versao, bruto=row; estado=json.loads(bruto)
        conn.execute('BEGIN')
        try:
            produtos=catalogo(conn.cursor())
        except ErroAssistente as erro:
            produtos={}; flash(str(erro),'erro')
        conn.rollback()
    finally:
        conn.close()
    if request.method=='POST':
        if not secrets.compare_digest(token.encode(),request.form.get('csrf','').encode()):
            return 'Requisição inválida',403
        acao=request.form.get('acao')
        if request.form.get('versao')!=str(versao):
            flash('A conversa mudou. Confira o estado atual antes de continuar.','erro')
            return redirect(url_for('assistente'))
        if acao in ('analisar','reiniciar'):
            session.pop('assistente_proposta',None)
            try:
                novo, apto = (estado_novo(),False) if acao=='reiniciar' else responder(request.form.get('mensagem','').strip(),produtos,estado)
                conn=conectar()
                try:
                    cur=conn.execute('UPDATE assistente_conversas SET versao=versao+1,estado=? WHERE id=? AND usuario=? AND versao=?',(json.dumps(novo,ensure_ascii=False),cid,usuario,versao))
                    if cur.rowcount!=1:
                        raise ErroAssistente('A conversa mudou durante a análise. Tente novamente.')
                    conn.commit()
                finally:
                    conn.close()
                if apto:
                    linhas=linhas_carrinho(novo,produtos)
                    session['assistente_proposta']=dict(token=secrets.token_urlsafe(24),expira=int(time.time())+600,user=usuario,cid=cid,versao=versao+1,itens=[[i['id'],i['quantidade'],i['preco_centavos'],i['nome']] for i in linhas])
            except (ErroAssistente,sqlite3.Error) as erro:
                flash(str(erro) if isinstance(erro,ErroAssistente) else 'Não foi possível consultar o estoque.','erro')
            return redirect(url_for('assistente'))
        elif acao=='confirmar':
            r=session.get('assistente_proposta')
            if not r or r.get('cid')!=cid or r.get('versao')!=versao or r['user']!=usuario or r['expira']<time.time() or not secrets.compare_digest(r['token'].encode(),request.form.get('proposta','').encode()) or request.form.get('conferido')!='sim':
                flash('Proposta inválida, expirada ou não conferida. Analise novamente.','erro')
                return redirect(url_for('assistente'))
            conn=conectar()
            try:
                c=conn.cursor(); c.execute('BEGIN IMMEDIATE')
                if c.execute('SELECT versao FROM assistente_conversas WHERE id=? AND usuario=?',(cid,usuario)).fetchone()!=(versao,):
                    raise ValueError('A conversa mudou. Analise novamente.')
                if c.execute('SELECT pedido_id FROM assistente_confirmacoes WHERE token=?',(r['token'],)).fetchone():
                    raise ValueError('Esta proposta já foi confirmada.')
                if [[pid,qtd] for pid,qtd,_,_ in r['itens']]!=estado['carrinho']:
                    raise ValueError('O carrinho mudou. Analise novamente.')
                for pid,qtd,preco,nome in r['itens']:
                    atual=c.execute('SELECT preco,nome FROM produtos WHERE id=?',(pid,)).fetchone()
                    if not atual or centavos(atual[0])!=preco or atual[1]!=nome:
                        raise ValueError('O catálogo ou preço mudou. Analise novamente.')
                numero=criar_pedido(c,request.form.get('cliente',''),[(pid,qtd) for pid,qtd,_,_ in r['itens']],usuario)
                c.execute('INSERT INTO assistente_confirmacoes(token,pedido_id) VALUES (?,?)',(r['token'],numero))
                estado['carrinho']=[]
                estado['historico']=(estado['historico']+[{'role':'assistente','texto':f'Pedido #{numero} reservado pelo funcionário.'}])[-20:]
                c.execute('UPDATE assistente_conversas SET versao=versao+1,estado=? WHERE id=? AND usuario=?',(json.dumps(estado,ensure_ascii=False),cid,usuario))
                conn.commit(); session.pop('assistente_proposta',None)
                flash(f'Pedido #{numero} reservado a partir da proposta da IA.','ok')
                return redirect(url_for('pedidos'))
            except (ValueError,sqlite3.Error) as erro:
                conn.rollback(); session.pop('assistente_proposta',None)
                flash(str(erro) if isinstance(erro,ValueError) else 'Não foi possível confirmar o pedido.','erro')
                return redirect(url_for('assistente'))
            finally:
                conn.close()
        else:
            return 'Ação inválida',400
    linhas=linhas_carrinho(estado,produtos)
    r=session.get('assistente_proposta') or {}
    proposta=r.get('token') if r.get('cid')==cid and r.get('versao')==versao and r.get('user')==usuario and r.get('expira',0)>=time.time() and linhas and all(i['quantidade']<=i['disponivel'] for i in linhas) and r.get('itens')==[[i['id'],i['quantidade'],i['preco_centavos'],i['nome']] for i in linhas] else None
    return render_template('assistente.html',csrf=token,versao=versao,historico=estado['historico'],linhas=linhas,total=sum(i['subtotal_centavos'] for i in linhas),proposta=proposta)


# ---------------- CENTRAL DE ATENDIMENTO ----------------
@app.route('/atendimento', methods=['GET', 'POST'])
@login_required
def atendimento():
    usuario = session['user']
    cid = request.form.get('cid', '') if request.method == 'POST' else request.args.get('cid', '')
    busca = request.args.get('busca', '')[:120]
    conn = conectar()
    try:
        if request.method == 'POST':
            # O CSRF global protege esta rota; a versão impede ações em páginas antigas.
            acao = request.form.get('acao')
            ancora = None
            try:
                if acao == 'criar':
                    conn.execute('BEGIN IMMEDIATE')
                    cid = central.criar_atendimento(
                        conn.cursor(), usuario, request.form.get('cliente', ''),
                        canal=request.form.get('canal', 'local'),
                    )
                    conn.commit()
                    flash('Atendimento criado.', 'ok')
                elif acao == 'analisar':
                    mensagem = request.form.get('mensagem', '').strip()
                    versao = int(request.form.get('versao', ''))
                    conn.execute('BEGIN IMMEDIATE')
                    analise = central.receber_mensagem(conn.cursor(), usuario, cid, versao, mensagem)
                    conn.commit()
                    if analise is not None:
                        estado, versao = analise
                        # Nenhum lock durante a chamada ao Ollama.
                        conn.execute('BEGIN')
                        produtos = catalogo(conn.cursor())
                        conn.rollback()
                        novo, apto = responder(mensagem, produtos, estado)
                        conn.execute('BEGIN IMMEDIATE')
                        central.salvar_resposta(conn.cursor(), usuario, cid, versao, novo, apto, produtos)
                        conn.commit()
                elif acao in ('assumir', 'responder_humano', 'devolver_ia', 'revisar_carrinho'):
                    versao = int(request.form.get('versao', ''))
                    conn.execute('BEGIN IMMEDIATE')
                    c = conn.cursor()
                    if acao == 'assumir':
                        central.assumir(c, usuario, cid, versao)
                    elif acao == 'responder_humano':
                        central.responder_humano(c, usuario, cid, versao, request.form.get('mensagem', ''))
                    elif acao == 'devolver_ia':
                        central.devolver_ia(c, usuario, cid, versao)
                    else:
                        central.revisar_carrinho(c, usuario, cid, versao, catalogo(c))
                    conn.commit()
                elif acao == 'confirmar':
                    versao = int(request.form.get('versao', ''))
                    conn.execute('BEGIN IMMEDIATE')
                    numero = central.confirmar(conn.cursor(), usuario, cid, versao,
                        request.form.get('proposta', ''), request.form.get('conferido') == 'sim')
                    conn.commit()
                    flash(f'Pedido #{numero} reservado. Confira na aba Pedidos.', 'ok')
                else:
                    return 'Ação inválida', 400
            except (ValueError, sqlite3.Error) as erro:
                conn.rollback()
                flash(str(erro) if isinstance(erro, ValueError) else 'Não foi possível gravar o atendimento. Tente novamente.', 'erro')
                ancora = 'conteudo-principal'
            return redirect(url_for('atendimento', cid=cid or None, busca=busca or None, _anchor=ancora))
        conn.execute('BEGIN')
        lista = central.listar(conn.cursor(), usuario, busca)
        atual = central.carregar(conn.cursor(), usuario, cid) if cid else (central.carregar(conn.cursor(), usuario, lista[0]['id']) if lista else None)
        if cid and atual is None:
            return 'Atendimento não encontrado.', 404
        produtos = {}
        catalogo_indisponivel = False
        if atual:
            try:
                produtos = catalogo(conn.cursor())
            except ErroAssistente as erro:
                catalogo_indisponivel = True
                flash(str(erro), 'erro')
        linhas = linhas_carrinho(atual['estado'], produtos) if atual else []
        proposta = central.proposta_visivel(atual, produtos) if atual else None
        conn.rollback()
        return render_template('atendimento.html', atendimentos=lista, atual=atual, busca=busca,
            linhas=linhas, total=sum(i['subtotal_centavos'] for i in linhas), proposta=proposta,
            catalogo_indisponivel=catalogo_indisponivel)
    finally:
        conn.close()


@app.route('/webhooks/whatsapp', methods=['GET', 'POST'])
def webhook_whatsapp():
    token = os.environ.get('WHATSAPP_VERIFY_TOKEN', '')
    segredo = os.environ.get('WHATSAPP_APP_SECRET', '')
    waba_id = os.environ.get('WHATSAPP_WABA_ID', '')
    numero_id = os.environ.get('WHATSAPP_PHONE_NUMBER_ID', '')
    if not all(valor.strip() for valor in (token, segredo, waba_id, numero_id)):
        return '', 503

    if request.method != 'POST':
        recebido = request.args.get('hub.verify_token', '')
        desafio = request.args.get('hub.challenge', '')
        if (request.args.get('hub.mode') != 'subscribe' or not desafio
                or not secrets.compare_digest(token.encode(), recebido.encode())):
            return '', 403
        return Response(desafio, mimetype='text/plain')

    assinatura = request.headers.get('X-Hub-Signature-256', '')
    if len(assinatura) != 71 or not assinatura.startswith('sha256='):
        return '', 403

    limite = 3 * 1024 * 1024
    corpo = request.stream.read(limite + 1)
    if len(corpo) > limite:
        return '', 413
    calculada = 'sha256=' + hmac.digest(segredo.encode(), corpo, 'sha256').hex()
    if not secrets.compare_digest(calculada.encode(), assinatura.encode()):
        return '', 403

    try:
        mensagens = list(extrair_mensagens(json.loads(corpo), waba_id, numero_id))
    except (ValueError, RecursionError):
        return '', 400

    if mensagens:
        try:
            with closing(conectar()) as conn:
                integrar_whatsapp(conn, numero_id, mensagens)
        except sqlite3.Error:
            app.logger.warning('Falha ao persistir lote recebido pelo webhook do WhatsApp.')
            return '', 503
    return '', 200


def main():
    from argparse import ArgumentParser

    parser = ArgumentParser(description='MotoERP', allow_abbrev=False)
    parser.add_argument('--preparar-banco', action='store_true',
                        help='Criar ou migrar o banco e preparar os usuários, sem iniciar o servidor.')
    args = parser.parse_args()
    try:
        if args.preparar_banco:
            senhas = criar_tabelas(com_usuarios=True)
            if senhas:
                seguranca.exibir_senhas_iniciais(senhas)
            print(f'Banco preparado em {caminho_banco()}.')
            return
        inicializar()
    except (BancoNaoPreparado, ValueError, sqlite3.Error, OSError) as erro:
        raise SystemExit(f'MotoERP não iniciado. {erro}') from None
    # Só abre para este computador. Para ligar o modo de depuração (só em desenvolvimento):
    # defina MOTOERP_DEBUG=1 antes de rodar.
    app.run(host="127.0.0.1", debug=os.environ.get("MOTOERP_DEBUG") == "1")


if __name__ == "__main__":
    main()
