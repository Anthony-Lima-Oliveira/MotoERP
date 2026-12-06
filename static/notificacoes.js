(() => {
    const raiz = document.getElementById('notificacoes');
    if (!raiz) return;
    const sino = document.getElementById('notif-sino');
    const painel = document.getElementById('notif-painel');
    const contador = document.getElementById('notif-contador');
    const lista = document.getElementById('notif-lista');
    const estado = document.getElementById('notif-estado');
    const anuncio = document.getElementById('notif-anuncio');
    const som = document.getElementById('notif-som');
    const moeda = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
    const status = {reservado:'Reservado', separando:'Em separação', pronto:'Pronto para retirada', finalizado:'Finalizado', cancelado:'Cancelado'};
    let ultimo = null, geracao = 0, audio = null, somAtivo = false, parado = false, emLeitura = false;

    function abrir(aberto) {
        painel.hidden = !aberto;
        sino.setAttribute('aria-expanded', String(aberto));
    }
    sino.addEventListener('click', () => abrir(painel.hidden));
    document.addEventListener('click', e => { if (!raiz.contains(e.target)) abrir(false); });
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape' && !painel.hidden) { abrir(false); sino.focus(); }
    });

    function tocar() {
        if (!somAtivo || !audio || audio.state !== 'running') return;
        const oscilador = audio.createOscillator(), ganho = audio.createGain();
        oscilador.frequency.value = 660;
        ganho.gain.setValueAtTime(0.10, audio.currentTime);
        ganho.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + 0.25);
        oscilador.connect(ganho); ganho.connect(audio.destination);
        oscilador.start(); oscilador.stop(audio.currentTime + 0.25);
    }
    som.addEventListener('click', async () => {
        if (somAtivo) { somAtivo = false; som.textContent = 'Ativar som'; som.setAttribute('aria-pressed','false'); return; }
        try {
            const Audio = window.AudioContext || window.webkitAudioContext;
            if (!Audio) throw Error('Áudio indisponível');
            audio = audio || new Audio();
            await audio.resume();
            somAtivo = audio.state === 'running';
            som.textContent = somAtivo ? 'Desativar som' : 'Ativar som';
            som.setAttribute('aria-pressed', String(somAtivo));
            if (somAtivo) tocar();
            else estado.textContent = 'O navegador não liberou o som.';
        } catch (_) { estado.textContent = 'Som indisponível neste navegador.'; }
    });

    function texto(tag, valor, classe) {
        const el = document.createElement(tag);
        el.textContent = valor;
        if (classe) el.className = classe;
        return el;
    }
    function renderizar(dados) {
        contador.hidden = dados.nao_lidas === 0;
        contador.textContent = dados.nao_lidas > 99 ? '99+' : String(dados.nao_lidas);
        sino.setAttribute('aria-label', `Notificações: ${dados.nao_lidas} não lidas`);
        estado.textContent = dados.itens.length ? `${dados.nao_lidas} não lida(s). Exibindo até 50 notificações.` : 'Nenhum novo pedido desde a instalação.';
        const focado = document.activeElement;
        // Não substituir a lista a cada consulta se nada mudou, preservando foco e rolagem.
        const chave = JSON.stringify(dados.itens);
        if (lista.dataset.chave === chave) return;
        const foco = lista.contains(focado) ? focado.dataset.foco : null;
        lista.dataset.chave = chave;
        lista.replaceChildren();
        for (const item of dados.itens) {
            const bloco = document.createElement('article');
            bloco.className = 'notif-item' + (item.nao_lida ? ' nova' : '');
            bloco.append(texto('strong', `Pedido #${item.pedido_id}${item.nao_lida ? ' (novo)' : ''}`),
                texto('p', item.cliente), texto('p', moeda.format(item.total_centavos / 100)),
                texto('p', status[item.status] || item.status, 'sub'),
                texto('p', item.origem, 'sub'),
                texto('p', `${item.criado_em}, por ${item.criado_por}`, 'sub'));
            const acoes = document.createElement('div'); acoes.className = 'notif-acoes';
            const link = texto('a', 'Visualizar pedido');
            link.href = raiz.dataset.pedidos + '#pedido-' + item.pedido_id;
            link.dataset.foco = 'ver-' + item.pedido_id;
            acoes.append(link);
            if (item.nao_lida) {
                const botao = texto('button', 'Marcar como lida', 'btn btn-fantasma btn-pequeno');
                botao.type = 'button'; botao.dataset.foco = 'ler-' + item.pedido_id;
                botao.addEventListener('click', () => marcar(item.pedido_id, botao));
                acoes.append(botao);
            }
            bloco.append(acoes); lista.append(bloco);
        }
        if (foco) {
            const novo = Array.from(lista.querySelectorAll('[data-foco]')).find(el => el.dataset.foco === foco);
            const pedido = foco.startsWith('ler-') && lista.querySelector(`[data-foco="ver-${foco.slice(4)}"]`);
            (novo || pedido || sino).focus();
        }
    }
    async function consultar() {
        if (parado || emLeitura) return;
        const atual = ++geracao;
        try {
            const r = await fetch(raiz.dataset.lista, {cache:'no-store', credentials:'same-origin'});
            if (r.status === 401 || r.redirected) { parado = true; estado.textContent = 'Sessão expirada. Entre novamente.'; return; }
            if (!r.ok) throw Error('Consulta indisponível');
            const dados = await r.json();
            if (atual !== geracao) return;
            if (ultimo !== null && dados.ultimo_id > ultimo) {
                anuncio.textContent = `Novo pedido #${dados.ultimo_id} recebido.`;
                tocar();
            }
            ultimo = dados.ultimo_id;
            renderizar(dados);
        } catch (_) { if (atual === geracao) estado.textContent = 'Não foi possível atualizar. Tentaremos novamente.'; }
    }
    async function marcar(id, botao) {
        if (emLeitura || parado || botao.getAttribute('aria-disabled') === 'true') return;
        emLeitura = true; ++geracao; botao.setAttribute('aria-disabled', 'true');
        try {
            const url = raiz.dataset.ler.replace(/\/0\/ler$/, `/${id}/ler`);
            const r = await fetch(url, {method:'POST', credentials:'same-origin', body:new URLSearchParams({csrf:raiz.dataset.csrf})});
            if (!r.ok || r.redirected || !(await r.json()).ok) throw Error('Leitura não registrada');
            emLeitura = false; await consultar();
        } catch (_) { estado.textContent = 'Não foi possível marcar como lida. Tente novamente.'; }
        finally { emLeitura = false; botao.removeAttribute('aria-disabled'); }
    }
    async function ciclo() { await consultar(); if (!parado) setTimeout(ciclo, 8000); }
    ciclo();
})();
