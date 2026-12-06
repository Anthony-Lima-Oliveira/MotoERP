(() => {
    const estoque = document.querySelector('.estoque-pagina');
    if (!estoque) return;

    let listagem = estoque.querySelector('[data-estoque-listagem]');
    const contagem = estoque.querySelector('[data-estoque-contagem]');
    const feedback = estoque.querySelector('[data-estoque-feedback]');
    let consulta;
    let podeCancelarAoEditar = false;

    async function atualizar(url, registrarHistorico) {
        consulta?.abort();
        const atual = new AbortController();
        consulta = atual;
        podeCancelarAoEditar = registrarHistorico;
        listagem.setAttribute('aria-busy', 'true');
        feedback.classList.remove('sr-only');
        feedback.textContent = 'Atualizando produtos…';

        try {
            const resposta = await fetch(url, {signal: atual.signal, credentials: 'same-origin'});
            if (consulta !== atual) return;
            if (resposta.redirected) {
                window.location.assign(url);
                return;
            }
            if (!resposta.ok) throw new Error('Resposta indisponível');

            const pagina = new DOMParser().parseFromString(await resposta.text(), 'text/html');
            if (consulta !== atual) return;
            const resultado = pagina.querySelector('[data-estoque-listagem]');
            const total = pagina.querySelector('[data-estoque-contagem]');
            if (!resultado || !total) throw new Error('Listagem indisponível');

            const foco = document.activeElement;
            const manterFoco = listagem.contains(foco);
            if (registrarHistorico && url.href !== window.location.href) history.pushState(null, '', url);
            listagem.replaceWith(resultado);
            listagem = resultado;
            contagem.textContent = total.textContent.trim();
            feedback.classList.add('sr-only');
            feedback.textContent = contagem.textContent + '.';
            if (manterFoco) {
                const destino = (foco.id && document.getElementById(foco.id)) || listagem.querySelector('#f-busca');
                destino?.focus({preventScroll: true});
            }
        } catch (erro) {
            if (consulta !== atual || erro.name === 'AbortError') return;
            const link = document.createElement('a');
            link.href = url.href;
            link.textContent = 'Recarregar resultados';
            feedback.replaceChildren('Não foi possível atualizar os produtos. ', link);
        } finally {
            if (consulta === atual) {
                consulta = null;
                listagem.removeAttribute('aria-busy');
            }
        }
    }

    estoque.addEventListener('input', evento => {
        if (!consulta || !podeCancelarAoEditar || !evento.target.closest('[data-estoque-filtros]')) return;
        consulta.abort();
        consulta = null;
        listagem.removeAttribute('aria-busy');
        feedback.textContent = '';
    });

    estoque.addEventListener('submit', evento => {
        const formulario = evento.target;
        if (!formulario.matches('[data-estoque-filtros]')) return;
        evento.preventDefault();
        const url = new URL(formulario.action);
        for (const [nome, valor] of new FormData(formulario)) {
            if (valor !== '') url.searchParams.set(nome, valor);
        }
        atualizar(url, true);
    });

    estoque.addEventListener('click', evento => {
        const link = evento.target.closest('[data-estoque-get]');
        if (!link || evento.defaultPrevented || evento.button !== 0 || evento.metaKey || evento.ctrlKey || evento.shiftKey || evento.altKey) return;
        evento.preventDefault();
        atualizar(new URL(link.href), true);
    });

    window.addEventListener('popstate', () => atualizar(new URL(window.location.href), false));
})();
