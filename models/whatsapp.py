"""Entrada persistente de mensagens de texto recebidas pelo webhook da Meta."""
from collections import Counter

from models import atendimento


def criar_tabelas_whatsapp(c):
    c.execute('''CREATE TABLE IF NOT EXISTS whatsapp_conversas (
        atendimento_id TEXT PRIMARY KEY NOT NULL REFERENCES atendimentos(id),
        numero_id TEXT NOT NULL,
        bsuid TEXT,
        telefone TEXT,
        CHECK (bsuid IS NOT NULL OR telefone IS NOT NULL),
        UNIQUE (numero_id, bsuid),
        UNIQUE (numero_id, telefone)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS whatsapp_mensagens_recebidas (
        numero_id TEXT NOT NULL,
        mensagem_id TEXT NOT NULL,
        bsuid TEXT,
        telefone TEXT,
        texto TEXT NOT NULL,
        timestamp_whatsapp TEXT,
        PRIMARY KEY (numero_id, mensagem_id)
    )''')


def _validar_lista_de_objetos(itens):
    if not isinstance(itens, list) or any(not isinstance(item, dict) for item in itens):
        raise ValueError('Lista de eventos inválida.')
    return itens


def _identificador(valor):
    return valor if isinstance(valor, str) and valor.strip() else None


def _ler_texto(mensagem, numero_id):
    if mensagem.get('type') != 'text':
        return None
    mensagem_id = _identificador(mensagem.get('id'))
    bsuid = _identificador(mensagem.get('from_user_id'))
    telefone = _identificador(mensagem.get('from'))
    conteudo = mensagem.get('text')
    texto = conteudo.get('body') if isinstance(conteudo, dict) else None
    if not mensagem_id or not (bsuid or telefone) or not isinstance(texto, str):
        return None

    campos = dict(numero_id=numero_id, mensagem_id=mensagem_id, bsuid=bsuid, telefone=telefone,
                  texto=texto, timestamp_whatsapp=_identificador(mensagem.get('timestamp')))
    try:
        # O JSON aceita escapes de substitutos isolados que o SQLite não consegue gravar.
        for valor in campos.values():
            if valor is not None:
                valor.encode('utf-8')
    except UnicodeEncodeError:
        return None
    return campos


def extrair_mensagens(evento, waba_id, numero_id):
    if not isinstance(evento, dict) or evento.get('object') != 'whatsapp_business_account':
        raise ValueError('Evento de WhatsApp inválido.')

    for entrada in _validar_lista_de_objetos(evento.get('entry')):
        if entrada.get('id') != waba_id:
            continue
        for mudanca in _validar_lista_de_objetos(entrada.get('changes')):
            if mudanca.get('field') != 'messages':
                continue
            valor = mudanca.get('value')
            metadados = valor.get('metadata') if isinstance(valor, dict) else None
            if not isinstance(metadados, dict) or metadados.get('phone_number_id') != numero_id:
                continue

            # A Meta usa o mesmo campo para status, que chegam em value.statuses.
            for mensagem in _validar_lista_de_objetos(valor.get('messages', [])):
                campos = _ler_texto(mensagem, numero_id)
                if campos is not None:
                    yield campos


def gravar_mensagens(c, mensagens):
    c.executemany('''INSERT INTO whatsapp_mensagens_recebidas
        (numero_id, mensagem_id, bsuid, telefone, texto, timestamp_whatsapp)
        VALUES (:numero_id, :mensagem_id, :bsuid, :telefone, :texto, :timestamp_whatsapp)
        ON CONFLICT(numero_id, mensagem_id) DO NOTHING''', mensagens)


def _buscar_vinculo(c, numero_id, remetente):
    """Retorna os dados do vínculo, campos vazios para um novo ou None em conflito."""
    bsuid, telefone = remetente
    encontrados = c.execute('''SELECT atendimento_id, bsuid, telefone FROM whatsapp_conversas
        WHERE (numero_id=? AND bsuid=?) OR (numero_id=? AND telefone=?)''',
        (numero_id, bsuid, numero_id, telefone)).fetchall()
    if not encontrados:
        return None, None, None
    # Um identificador nunca substitui o outro nem autoriza unir dois históricos.
    _, bsuid_atual, telefone_atual = encontrados[0]
    if (len(encontrados) > 1 or (bsuid and bsuid_atual and bsuid != bsuid_atual)
            or (telefone and telefone_atual and telefone != telefone_atual)):
        return None
    return encontrados[0]


def _resolver_vinculo(c, operador, numero_id, remetente, vinculo):
    bsuid, telefone = remetente
    cid, bsuid_atual, telefone_atual = vinculo
    if cid is None:
        cid = atendimento.criar_whatsapp_oficial(c, operador, telefone)
        c.execute('''INSERT INTO whatsapp_conversas(atendimento_id, numero_id, bsuid, telefone)
                     VALUES (?, ?, ?, ?)''', (cid, numero_id, bsuid, telefone))
    elif (bsuid and not bsuid_atual) or (telefone and not telefone_atual):
        c.execute('''UPDATE whatsapp_conversas SET bsuid=?, telefone=? WHERE atendimento_id=?''',
                  (bsuid or bsuid_atual, telefone or telefone_atual, cid))
    return cid


def _pares_em_disputa(pares):
    compativeis = [par for par, vinculo in pares.items() if vinculo is not None]
    por_bsuid = Counter(b for b, _ in compativeis)
    por_telefone = Counter(t for _, t in compativeis)
    return {(b, t) for b, t in compativeis if por_bsuid[b] > 1 or por_telefone[t] > 1}


def vincular_pendentes(c, numero_id, operador):
    """Na transação de escrita, usar só dados persistidos, inclusive nas reentregas."""
    if not numero_id or not operador or not c.execute(
            'SELECT 1 FROM usuarios WHERE usuario=?', (operador,)).fetchone():
        return
    pendentes = c.execute('''SELECT rowid, bsuid, telefone FROM whatsapp_mensagens_recebidas
        WHERE atendimento_id IS NULL AND numero_id=? ORDER BY rowid''', (numero_id,)).fetchall()
    remetentes = {(b, t) for _, b, t in pendentes if b or t}
    # Resolver os pares antes de usar identificadores isolados, independentemente da ordem.
    pares = {par: _buscar_vinculo(c, numero_id, par) for par in remetentes if all(par)}
    disputas = _pares_em_disputa(pares)
    isolados = remetentes - pares.keys()
    resolvidos = {}
    for par, vinculo in pares.items():
        if par in disputas or vinculo is None:
            # O par permanece pendente. Suas partes isoladas já não são prova de identidade.
            bsuid, telefone = par
            isolados.discard((bsuid, None))
            isolados.discard((None, telefone))
            continue
        resolvidos[par] = _resolver_vinculo(c, operador, numero_id, par, vinculo)
    for remetente in isolados:
        vinculo = _buscar_vinculo(c, numero_id, remetente)
        resolvidos[remetente] = _resolver_vinculo(c, operador, numero_id, remetente, vinculo)

    for linha, bsuid, telefone in pendentes:
        cid = resolvidos.get((bsuid, telefone))
        if cid:
            c.execute('UPDATE whatsapp_mensagens_recebidas SET atendimento_id=? WHERE rowid=?', (cid, linha))
            atendimento.registrar_recebimento(c, cid)
