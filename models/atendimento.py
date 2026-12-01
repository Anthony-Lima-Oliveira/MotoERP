"""Atendimentos locais independentes. Escritas feitas em transações curtas."""
import json
import secrets
import time
from datetime import datetime

from models.assistente import centavos, ErroAssistente
from models.conversa import estado_novo, linhas_carrinho
from models.pedido import criar_pedido


class ErroAtendimento(ValueError):
    pass


def criar_tabelas_atendimento(c):
    c.execute('''CREATE TABLE IF NOT EXISTS atendimentos (
        id TEXT PRIMARY KEY, usuario TEXT NOT NULL, cliente TEXT NOT NULL,
        versao INTEGER NOT NULL DEFAULT 0, estado TEXT NOT NULL,
        proposta TEXT, atualizado_em TEXT NOT NULL)''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_atendimento_usuario ON atendimentos(usuario, atualizado_em)')


def agora():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')


def serializar(obj):
    return json.dumps(obj, ensure_ascii=False)


def criar_atendimento(c, usuario, cliente):
    cliente = cliente.strip()
    if not 1 <= len(cliente) <= 120:
        raise ErroAtendimento('Informe uma identificação de 1 a 120 caracteres.')
    cid = secrets.token_urlsafe(24)
    c.execute('INSERT INTO atendimentos (id,usuario,cliente,estado,atualizado_em) VALUES (?,?,?,?,?)',
              (cid, usuario, cliente, serializar(estado_novo()), agora()))
    return cid


def carregar(c, usuario, cid):
    row = c.execute('SELECT id,cliente,versao,estado,proposta,atualizado_em FROM atendimentos WHERE id=? AND usuario=?',
                    (cid, usuario)).fetchone()
    if row is None:
        return None
    return dict(id=row[0], cliente=row[1], versao=row[2], estado=json.loads(row[3]),
                proposta=json.loads(row[4]) if row[4] else None, atualizado_em=row[5])


def listar(c, usuario, busca=''):
    # Busca por texto literal (sem curingas). Limite apenas da lista, não do armazenamento.
    rows = c.execute('''SELECT id,cliente,estado,atualizado_em FROM atendimentos
        WHERE usuario=? AND instr(lower(cliente),lower(?))>0
        ORDER BY atualizado_em DESC,id LIMIT 100''', (usuario, busca)).fetchall()
    resultado = []
    for cid, cliente, bruto, atualizado in rows:
        estado = json.loads(bruto)
        historico = estado['historico']
        resultado.append(dict(id=cid, cliente=cliente, ultimo=historico[-1]['texto'] if historico else 'Sem mensagens',
                              itens=len(estado['carrinho']), atualizado_em=atualizado[:16]))
    return resultado


def iniciar_analise(c, usuario, cid, versao):
    """Invalida a proposta anterior antes de chamar a IA (sem manter lock durante a chamada)."""
    atual = carregar(c, usuario, cid)
    if atual is None or atual['versao'] != versao:
        raise ErroAtendimento('A conversa mudou ou não está disponível. Atualize a página.')
    cur = c.execute('UPDATE atendimentos SET versao=versao+1, proposta=NULL, atualizado_em=? WHERE id=? AND usuario=? AND versao=?',
                    (agora(), cid, usuario, versao))
    if cur.rowcount != 1:
        raise ErroAtendimento('A conversa mudou. Atualize a página.')
    return atual['estado'], versao + 1


def itens_proposta(linhas):
    return [[i['id'], i['quantidade'], i['preco_centavos'], i['nome']] for i in linhas]


def salvar_resposta(c, usuario, cid, versao, estado, apto, produtos):
    linhas = linhas_carrinho(estado, produtos)
    proposta = None
    if apto and linhas and all(0 < i['quantidade'] <= i['disponivel'] for i in linhas):
        proposta = dict(token=secrets.token_urlsafe(24), expira=int(time.time())+600,
                        versao=versao+1, itens=itens_proposta(linhas))
    cur = c.execute('''UPDATE atendimentos SET versao=versao+1, estado=?, proposta=?, atualizado_em=?
        WHERE id=? AND usuario=? AND versao=?''',
        (serializar(estado), serializar(proposta) if proposta else None, agora(), cid, usuario, versao))
    if cur.rowcount != 1:
        raise ErroAtendimento('A conversa mudou durante a análise. Envie a mensagem novamente.')


def proposta_visivel(atendimento, produtos):
    r = atendimento['proposta']
    linhas = linhas_carrinho(atendimento['estado'], produtos)
    if (r and r['versao'] == atendimento['versao'] and r['expira'] >= time.time()
            and linhas and all(0 < i['quantidade'] <= i['disponivel'] and i['id'] in produtos for i in linhas)
            and r['itens'] == itens_proposta(linhas)):
        return r['token']
    return None


def confirmar(c, usuario, cid, versao, token, conferido):
    """Chamar em BEGIN IMMEDIATE. Pedido, confirmação e limpeza do carrinho são atômicos."""
    atual = carregar(c, usuario, cid)
    r = atual['proposta'] if atual else None
    if (not atual or atual['versao'] != versao or not r or r['versao'] != versao
            or r['expira'] < time.time() or not conferido
            or not secrets.compare_digest(r['token'].encode(), token.encode())):
        raise ErroAtendimento('Proposta inválida, expirada ou não conferida. Analise novamente.')
    if c.execute('SELECT pedido_id FROM assistente_confirmacoes WHERE token=?', (r['token'],)).fetchone():
        raise ErroAtendimento('Esta proposta já foi confirmada.')
    estado = atual['estado']
    if [[pid, qtd] for pid, qtd, _, _ in r['itens']] != estado['carrinho']:
        raise ErroAtendimento('O carrinho mudou. Analise novamente.')
    for pid, qtd, preco, nome in r['itens']:
        produto = c.execute('SELECT preco,nome FROM produtos WHERE id=?', (pid,)).fetchone()
        if not produto or centavos(produto[0]) != preco or produto[1] != nome:
            raise ErroAtendimento('O catálogo ou preço mudou. Analise novamente.')
    numero = criar_pedido(c, atual['cliente'], [(pid,qtd) for pid,qtd,_,_ in r['itens']], usuario)
    c.execute('INSERT INTO assistente_confirmacoes(token,pedido_id) VALUES (?,?)', (r['token'],numero))
    estado['carrinho'] = []
    estado['historico'] = (estado['historico'] + [dict(role='assistente', texto=f'Pedido #{numero} reservado pelo funcionário.')])[-20:]
    cur = c.execute('''UPDATE atendimentos SET versao=versao+1, estado=?, proposta=NULL, atualizado_em=?
        WHERE id=? AND usuario=? AND versao=?''', (serializar(estado), agora(), cid, usuario, versao))
    if cur.rowcount != 1:
        raise ErroAtendimento('A conversa mudou. Analise novamente.')
    return numero
