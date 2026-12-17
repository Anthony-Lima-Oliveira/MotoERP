"""Atendimentos independentes. Escritas feitas em transações curtas."""
import json
import secrets
import re
import unicodedata
import time
from datetime import datetime

from models.assistente import centavos
from models.conversa import estado_novo, linhas_carrinho
from models.pedido import criar_pedido


class ErroAtendimento(ValueError):
    pass


def criar_tabelas_atendimento(c):
    c.execute('''CREATE TABLE IF NOT EXISTS atendimentos (
        id TEXT PRIMARY KEY, usuario TEXT NOT NULL, cliente TEXT NOT NULL,
        versao INTEGER NOT NULL DEFAULT 0, estado TEXT NOT NULL,
        proposta TEXT, atualizado_em TEXT NOT NULL,
        modo TEXT NOT NULL DEFAULT 'ia' CHECK(modo IN ('ia','aguardando','humano')))''')
    if 'modo' not in [r[1] for r in c.execute('PRAGMA table_info(atendimentos)')]:
        c.execute("ALTER TABLE atendimentos ADD COLUMN modo TEXT NOT NULL DEFAULT 'ia' CHECK(modo IN ('ia','aguardando','humano'))")
    c.execute('CREATE INDEX IF NOT EXISTS idx_atendimento_usuario ON atendimentos(usuario, atualizado_em)')


def agora():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')


def serializar(obj):
    return json.dumps(obj, ensure_ascii=False)


def criar_atendimento(c, usuario, cliente, canal='local'):
    cliente = cliente.strip()
    if not 1 <= len(cliente) <= 120:
        raise ErroAtendimento('Informe uma identificação de 1 a 120 caracteres.')
    if canal not in ('local', 'whatsapp_simulado'):
        raise ErroAtendimento('Selecione um canal de atendimento válido.')
    return _inserir_atendimento(c, usuario, cliente, canal, 'ia')


def criar_whatsapp_oficial(c, usuario, telefone):
    final = telefone[-4:] if telefone and telefone.isdecimal() and len(telefone) > 4 else None
    cliente = f'Cliente •••• {final}' if final else f'Cliente {secrets.token_hex(3).upper()}'
    return _inserir_atendimento(c, usuario, cliente, 'whatsapp_oficial', 'aguardando')


def _inserir_atendimento(c, usuario, cliente, canal, modo):
    cid = secrets.token_urlsafe(24)
    estado = {**estado_novo(), 'canal': canal}
    c.execute('INSERT INTO atendimentos (id,usuario,cliente,estado,atualizado_em,modo) VALUES (?,?,?,?,?,?)',
              (cid, usuario, cliente, serializar(estado), agora(), modo))
    return cid


def registrar_recebimento(c, cid):
    c.execute('''UPDATE atendimentos SET versao=versao+1, atualizado_em=?, proposta=NULL
                 WHERE id=?''', (agora(), cid))


def carregar(c, usuario, cid):
    row = c.execute('SELECT id,cliente,versao,estado,proposta,atualizado_em,modo FROM atendimentos WHERE id=? AND usuario=?',
                    (cid, usuario)).fetchone()
    if row is None:
        return None
    estado = json.loads(row[3])
    if estado.get('canal') == 'whatsapp_oficial':
        # O histórico oficial fica na tabela de entrada, sem o corte de contexto da IA.
        mensagens = c.execute('''SELECT texto FROM whatsapp_mensagens_recebidas
            WHERE atendimento_id=? ORDER BY rowid''', (cid,))
        estado['historico'] = [dict(role='cliente', texto=texto) for texto, in mensagens]
    return dict(id=row[0], cliente=row[1], versao=row[2], estado=estado,
                proposta=json.loads(row[4]) if row[4] else None, atualizado_em=row[5], modo=row[6])


def listar(c, usuario, busca=''):
    # Busca por texto literal (sem curingas). Limite apenas da lista, não do armazenamento.
    rows = c.execute('''SELECT id,cliente,estado,atualizado_em,modo,
        (SELECT substr(texto,1,160) FROM whatsapp_mensagens_recebidas
         WHERE atendimento_id=atendimentos.id ORDER BY rowid DESC LIMIT 1)
        FROM atendimentos
        WHERE usuario=? AND instr(lower(cliente),lower(?))>0
        ORDER BY atualizado_em DESC,id LIMIT 100''', (usuario, busca)).fetchall()
    resultado = []
    for cid, cliente, bruto, atualizado, modo, recebida in rows:
        estado = json.loads(bruto)
        historico = estado['historico']
        ultimo = historico[-1]['texto'] if historico else 'Sem mensagens'
        resultado.append(dict(id=cid, cliente=cliente, ultimo=recebida if recebida is not None else ultimo,
                              itens=len(estado['carrinho']), atualizado_em=atualizado[:16], modo=modo,
                              canal=estado.get('canal', 'local')))
    return resultado


def exigir_atual(c, usuario, cid, versao):
    atual = carregar(c, usuario, cid)
    if atual is None or atual['versao'] != versao:
        raise ErroAtendimento('A conversa mudou ou não está disponível. Atualize a página.')
    if atual['estado'].get('canal') == 'whatsapp_oficial':
        raise ErroAtendimento('O WhatsApp oficial está disponível somente para leitura.')
    return atual


def acrescentar(estado, *mensagens):
    return {**estado, 'historico': (estado['historico'] + list(mensagens))[-20:]}


def gravar_estado(c, usuario, atual, estado, modo, proposta=None):
    """Uma única atualização condicional; a versão invalida respostas e propostas antigas."""
    cur = c.execute('''UPDATE atendimentos SET versao=versao+1, estado=?, modo=?, proposta=?, atualizado_em=?
        WHERE id=? AND usuario=? AND versao=? AND modo=?''',
        (serializar(estado), modo, serializar(proposta) if proposta else None, agora(),
         atual['id'], usuario, atual['versao'], atual['modo']))
    if cur.rowcount != 1:
        raise ErroAtendimento('A conversa mudou. Atualize a página.')


def texto_valido(mensagem):
    if not isinstance(mensagem, str) or not 1 <= len(mensagem.strip()) <= 1000:
        raise ErroAtendimento('Digite uma mensagem de 1 a 1000 caracteres.')
    return mensagem.strip()


def solicita_humano(mensagem):
    """Reconhece solicitações explícitas sem depender da interpretação do modelo."""
    texto = unicodedata.normalize('NFKD', mensagem.casefold())
    texto = ''.join(ch for ch in texto if not unicodedata.combining(ch))
    texto = re.sub(r'[^a-z0-9 ]+', ' ', texto)
    texto = ' '.join(texto.split())
    pessoa = r'(?:um |uma |o |a |algum |alguma )?(?:vendedor(?:a)?|atendente(?: humano| humana)?|funcionario(?:a)?|humano(?:a)?|pessoa(?: real)?|balconista|atendimento humano)'
    if re.search(r'\bnao\s+(?:quero|preciso|gostaria|posso|pode|chame|chama|transfira|transfere)\b', texto):
        return False
    return bool(re.search(r'\b(?:falar|conversar|entrar em contato)\s+com\s+' + pessoa + r'\b', texto)
                or re.search(r'\b(?:chama|chame|chamar|quero|preciso de|me passa|me passe|transfere para|transfira para)\s+' + pessoa + r'\b', texto)
                or re.fullmatch(r'(?:atendimento humano|atendente humano|falar com humano|humano|vendedor|atendente)', texto))


def iniciar_analise(c, usuario, cid, versao, mensagem=None):
    """Invalida a proposta e preserva a mensagem mesmo se a IA for interrompida."""
    atual = exigir_atual(c, usuario, cid, versao)
    if atual['modo'] != 'ia':
        raise ErroAtendimento('A IA está pausada neste atendimento.')
    estado = atual['estado']
    salvo = acrescentar(estado, dict(role='cliente', texto=texto_valido(mensagem))) if mensagem is not None else estado
    gravar_estado(c, usuario, atual, salvo, 'ia')
    # O modelo recebe o contexto anterior; responder acrescentará a mensagem uma só vez.
    return estado, versao + 1


def receber_mensagem(c, usuario, cid, versao, mensagem):
    """Retorna contexto para IA, ou None quando a mensagem foi salva sem IA."""
    mensagem = texto_valido(mensagem)
    atual = exigir_atual(c, usuario, cid, versao)
    modo = atual['modo']
    if modo == 'ia' and not solicita_humano(mensagem):
        return iniciar_analise(c, usuario, cid, versao, mensagem)
    estado = acrescentar(atual['estado'], dict(role='cliente', texto=mensagem))
    if modo == 'ia':
        modo = 'aguardando'
        estado = acrescentar(estado, dict(role='sistema', texto='Solicitação recebida. Aguarde um funcionário assumir o atendimento.'))
    gravar_estado(c, usuario, atual, estado, modo)
    return None


def assumir(c, usuario, cid, versao):
    atual = exigir_atual(c, usuario, cid, versao)
    if atual['modo'] not in ('ia', 'aguardando'):
        raise ErroAtendimento('O atendimento já está em modo humano.')
    estado = acrescentar(atual['estado'], dict(role='sistema', texto=f'{usuario} assumiu o atendimento. A IA está pausada.'))
    gravar_estado(c, usuario, atual, estado, 'humano')


def responder_humano(c, usuario, cid, versao, mensagem):
    atual = exigir_atual(c, usuario, cid, versao)
    if atual['modo'] != 'humano':
        raise ErroAtendimento('Assuma o atendimento antes de responder.')
    estado = acrescentar(atual['estado'], dict(role='funcionario', texto=texto_valido(mensagem)))
    gravar_estado(c, usuario, atual, estado, 'humano')


def devolver_ia(c, usuario, cid, versao):
    atual = exigir_atual(c, usuario, cid, versao)
    if atual['modo'] != 'humano':
        raise ErroAtendimento('Somente atendimentos humanos podem ser devolvidos à IA.')
    estado = acrescentar(atual['estado'], dict(role='sistema', texto='Atendimento devolvido à IA. Ela responderá à próxima mensagem do cliente.'))
    gravar_estado(c, usuario, atual, estado, 'ia')


def revisar_carrinho(c, usuario, cid, versao, produtos):
    atual = exigir_atual(c, usuario, cid, versao)
    if atual['modo'] != 'humano':
        raise ErroAtendimento('Assuma o atendimento para revisar o carrinho manualmente.')
    linhas = linhas_carrinho(atual['estado'], produtos)
    if not linhas or not all(i['id'] in produtos and 0 < i['quantidade'] <= i['disponivel'] for i in linhas):
        raise ErroAtendimento('Carrinho vazio ou estoque insuficiente. Não foi criada uma proposta.')
    proposta = dict(token=secrets.token_urlsafe(24), expira=int(time.time())+600,
                    versao=versao+1, itens=itens_proposta(linhas))
    gravar_estado(c, usuario, atual, atual['estado'], 'humano', proposta)


def itens_proposta(linhas):
    return [[i['id'], i['quantidade'], i['preco_centavos'], i['nome']] for i in linhas]


def salvar_resposta(c, usuario, cid, versao, estado, apto, produtos):
    linhas = linhas_carrinho(estado, produtos)
    proposta = None
    if apto and linhas and all(0 < i['quantidade'] <= i['disponivel'] for i in linhas):
        proposta = dict(token=secrets.token_urlsafe(24), expira=int(time.time())+600,
                        versao=versao+1, itens=itens_proposta(linhas))
    cur = c.execute('''UPDATE atendimentos SET versao=versao+1, estado=?, proposta=?, atualizado_em=?
        WHERE id=? AND usuario=? AND versao=? AND modo='ia'
        ''',
        (serializar(estado), serializar(proposta) if proposta else None, agora(), cid, usuario, versao))
    if cur.rowcount != 1:
        raise ErroAtendimento('A conversa mudou durante a análise. Envie a mensagem novamente.')


def proposta_visivel(atendimento, produtos):
    r = atendimento['proposta']
    linhas = linhas_carrinho(atendimento['estado'], produtos)
    if (atendimento['modo'] != 'aguardando' and r and r['versao'] == atendimento['versao'] and r['expira'] >= time.time()
            and linhas and all(0 < i['quantidade'] <= i['disponivel'] and i['id'] in produtos for i in linhas)
            and r['itens'] == itens_proposta(linhas)):
        return r['token']
    return None


def confirmar(c, usuario, cid, versao, token, conferido):
    """Chamar em BEGIN IMMEDIATE. Pedido, confirmação e limpeza do carrinho são atômicos."""
    atual = exigir_atual(c, usuario, cid, versao)
    r = atual['proposta']
    if (atual['modo'] == 'aguardando' or not r or r['versao'] != versao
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
    estado['historico'] = (estado['historico'] + [dict(role='sistema' if atual['modo'] == 'humano' else 'assistente', texto=f'Pedido #{numero} reservado pelo funcionário.')])[-20:]
    cur = c.execute('''UPDATE atendimentos SET versao=versao+1, estado=?, proposta=NULL, atualizado_em=?
        WHERE id=? AND usuario=? AND versao=?''', (serializar(estado), agora(), cid, usuario, versao))
    if cur.rowcount != 1:
        raise ErroAtendimento('A conversa mudou. Analise novamente.')
    return numero
