"""Entrada persistente de mensagens de texto recebidas pelo webhook da Meta."""


def criar_tabelas_whatsapp(c):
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
