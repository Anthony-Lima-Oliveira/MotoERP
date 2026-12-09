(() => {
    const lista = document.getElementById('venda-itens');
    const modelo = lista.firstElementChild.cloneNode(true);
    const confirmar = document.getElementById('venda-confirmar');
    const adicionar = document.getElementById('venda-adicionar');
    const statusItens = document.getElementById('venda-status');
    const aviso = document.getElementById('venda-alerta');
    const saidaTotal = document.getElementById('venda-total');
    const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
    const form = document.getElementById('form-venda');
    const maxItens = 50;
    let proximoItem = 2;
    let enviando = false;

    function atualizar() {
        let total = 0n;
        let valido = true;
        let temErros = false;
        const agrupados = new Map();
        for (const linha of lista.children) {
            const select = linha.querySelector('select');
            const opt = select.selectedOptions[0];
            const quantidade = linha.querySelector('[name=quantidade]');
            const qtd = Number(quantidade.value);
            const preco = Number(opt?.dataset.preco);
            const disponivel = Number(opt?.dataset.disponivel);
            const escolhido = !!select.value && !opt.disabled;
            const qtdValida = Number.isSafeInteger(qtd) && qtd > 0 && qtd <= 1000000;
            const correto = escolhido && qtdValida && Number.isSafeInteger(preco) && preco >= 0;
            linha.querySelector('[name=preco_visto]').value = escolhido ? opt.dataset.preco : '';

            const saldo = linha.querySelector('[data-saldo]');
            saldo.hidden = !escolhido;
            saldo.textContent = escolhido ? `Disponível para venda: ${disponivel.toLocaleString('pt-BR')}` : '';

            const subtotal = correto ? BigInt(qtd) * BigInt(preco) : 0n;
            linha.querySelector('[data-subtotal]').textContent = formatar(subtotal);
            total += subtotal;

            let mensagem = '';
            if (escolhido && !qtdValida) {
                mensagem = 'Informe uma quantidade inteira de 1 a 1.000.000.';
            } else if (correto) {
                const acumulado = (agrupados.get(select.value) || 0) + qtd;
                agrupados.set(select.value, acumulado);
                if (acumulado > disponivel || acumulado > 1000000) {
                    mensagem = 'A quantidade solicitada ultrapassa o estoque disponível ou o limite por produto.';
                }
            }
            mostrarErro(quantidade, linha.querySelector('[data-erro-quantidade]'), mensagem);
            temErros = temErros || !!mensagem;
            valido = valido && correto && !mensagem;
        }

        const totalFormatado = formatar(total);
        if (saidaTotal.textContent !== totalFormatado) saidaTotal.textContent = totalFormatado;
        aviso.hidden = !temErros;
        confirmar.disabled = enviando || !valido;

        adicionar.disabled = lista.children.length >= maxItens;
        for (const btn of lista.querySelectorAll('[data-remover]')) {
            btn.disabled = lista.children.length === 1;
            btn.hidden = false;
        }
    }

    function mostrarErro(campo, erro, mensagem) {
        if (erro.textContent !== mensagem) erro.textContent = mensagem;
        erro.hidden = !mensagem;
        if (mensagem) {
            campo.setAttribute('aria-invalid', 'true');
            campo.setAttribute('aria-describedby', erro.id);
        } else {
            campo.removeAttribute('aria-invalid');
            campo.removeAttribute('aria-describedby');
        }
    }

    function formatar(c) {
        // BigInt evita arredondar os centavos de valores muito grandes.
        return moeda.formatToParts(c / 100n).map(p => p.type === 'fraction' ? String(c % 100n).padStart(2, '0') : p.value).join('');
    }

    adicionar.hidden = false;
    adicionar.addEventListener('click', () => {
        if (adicionar.disabled) return;
        const linha = modelo.cloneNode(true);
        linha.querySelector('[data-erro-quantidade]').id = `venda-erro-${proximoItem++}`;
        lista.appendChild(linha);
        atualizar();
        linha.querySelector('select').focus();
        statusItens.textContent = adicionar.disabled ? `Limite de ${maxItens} itens atingido.` : 'Item adicionado.';
    });
    lista.addEventListener('click', e => {
        const botao = e.target.closest('[data-remover]');
        if (!botao || lista.children.length <= 1) return;
        const linha = botao.closest('.venda-item');
        const vizinha = linha.nextElementSibling || linha.previousElementSibling;
        linha.remove();
        atualizar();
        vizinha.querySelector('select').focus();
        statusItens.textContent = 'Item removido.';
    });
    lista.addEventListener('input', atualizar);
    lista.addEventListener('change', atualizar);
    form.addEventListener('submit', e => {
        atualizar();
        if (confirmar.disabled) {
            e.preventDefault();
            return;
        }
        enviando = true;
        confirmar.disabled = true;
        confirmar.textContent = 'Registrando…';
    });
    window.addEventListener('pageshow', e => {
        // Um formulário restaurado após o envio precisa de um novo token.
        if (e.persisted && enviando) window.location.reload();
    });
    atualizar();
})();
