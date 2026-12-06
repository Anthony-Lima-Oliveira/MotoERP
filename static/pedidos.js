(() => {
    const form = document.querySelector('[data-pedido-criar]');
    const lista = document.getElementById('itens');
    const modelo = document.getElementById('pedido-item-modelo');
    const adicionar = document.getElementById('adicionar');
    const total = form.querySelector('[data-pedido-total]');
    const limite = form.querySelector('[data-pedido-limite]');
    const saldo = document.getElementById('pedido-aviso-saldo');
    const reservar = form.querySelector('[type=submit]');
    const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });

    function formatar(centavos) {
        // Formata os centavos sem arredondar totais que excedem a precisão de Number.
        const fracao = String(centavos % 100n).padStart(2, '0');
        return moeda.formatToParts(centavos / 100n)
            .map(parte => parte.type === 'fraction' ? fracao : parte.value).join('');
    }

    function atualizar() {
        const grupos = new Map();
        let soma = 0n;
        let completo = true;

        for (const linha of lista.children) {
            const produto = linha.querySelector('select').selectedOptions[0];
            const quantidade = linha.querySelector('[name=quantidade]');
            const subtotal = linha.querySelector('[data-pedido-subtotal]');
            const disponibilidade = linha.querySelector('[data-pedido-disponivel]');
            const remover = linha.querySelector('[data-remover]');
            const valido = produto?.value && quantidade.value && quantidade.validity.valid;
            const preco = produto?.dataset.preco ? BigInt(produto.dataset.preco) : null;
            subtotal.parentElement.hidden = false;
            subtotal.textContent = '—';
            disponibilidade.hidden = !produto?.value;
            if (produto?.value) {
                const unidades = Math.max(0, Number(produto.dataset.disponivel));
                const saldoVisivel = `Disponível para reserva: ${unidades} un.`;
                disponibilidade.textContent = preco === null ? saldoVisivel : `${saldoVisivel} Preço unitário: ${formatar(preco)}.`;
            }
            remover.hidden = false;
            remover.disabled = lista.children.length <= 1;
            quantidade.removeAttribute('aria-invalid');
            quantidade.removeAttribute('aria-describedby');

            if (valido && preco !== null) {
                const valor = preco * BigInt(quantidade.valueAsNumber);
                subtotal.textContent = formatar(valor);
                soma += valor;
            } else {
                completo = false;
            }

            if (valido) {
                if (!grupos.has(produto.value)) grupos.set(produto.value, { produto, campos: [], unidades: 0 });
                const grupo = grupos.get(produto.value);
                grupo.unidades += quantidade.valueAsNumber;
                grupo.campos.push(quantidade);
            }
        }

        const avisos = [];
        for (const { produto, campos, unidades } of grupos.values()) {
            const disponivel = Math.max(0, Number(produto.dataset.disponivel));
            if (unidades <= disponivel) continue;
            avisos.push(`${produto.dataset.nome}: ${disponivel} un. disponíveis para ${unidades} solicitadas.`);
            for (const campo of campos) {
                campo.setAttribute('aria-invalid', 'true');
                campo.setAttribute('aria-describedby', saldo.id);
            }
        }

        const estimativa = completo ? formatar(soma) : '—';
        const aviso = avisos.join(' ');
        if (total.textContent !== estimativa) total.textContent = estimativa;
        if (saldo.textContent !== aviso) saldo.textContent = aviso;
        adicionar.disabled = lista.children.length >= 50;
        limite.textContent = adicionar.disabled ? 'Limite de 50 itens por pedido.' : '';
    }

    adicionar.hidden = false;
    form.querySelector('[data-pedido-revisao]').hidden = false;
    adicionar.addEventListener('click', () => {
        if (lista.children.length >= 50) return;
        lista.append(modelo.content.cloneNode(true));
        atualizar();
        lista.lastElementChild.querySelector('select').focus();
    });
    lista.addEventListener('click', evento => {
        const remover = evento.target.closest('[data-remover]');
        if (!remover || lista.children.length <= 1) return;
        const linha = remover.closest('.pedido-item');
        const vizinha = linha.nextElementSibling || linha.previousElementSibling;
        linha.remove();
        atualizar();
        vizinha.querySelector('select').focus();
    });
    lista.addEventListener('input', atualizar);
    form.addEventListener('submit', evento => {
        if (reservar.disabled) {
            evento.preventDefault();
            return;
        }
        reservar.disabled = true;
        reservar.textContent = 'Reservando…';
    });
    window.addEventListener('pageshow', () => {
        reservar.disabled = false;
        reservar.textContent = 'Reservar pedido';
        atualizar();
    });

    function mostrarPedidoVinculado() {
        if (!/^#pedido-\d+$/.test(location.hash)) return;
        const pedido = document.getElementById(location.hash.slice(1));
        if (!pedido) return;
        pedido.querySelector('[data-pedido-detalhes]').open = true;
        pedido.focus({ preventScroll: true });
    }

    atualizar();
    window.addEventListener('hashchange', mostrarPedidoVinculado);
    mostrarPedidoVinculado();
    form.querySelector('[data-pedido-erro]')?.focus();
})();
