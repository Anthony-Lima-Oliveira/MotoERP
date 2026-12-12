(() => {
    const raiz = document.documentElement;
    const posicao = document.getElementById('app-menu-posicao');
    const lateral = document.getElementById('app-lateral');
    const dialogo = document.getElementById('app-menu-dialogo');
    const alternar = document.getElementById('app-menu-alternar');
    const fechar = document.getElementById('app-menu-fechar');
    const compacto = window.matchMedia('(max-width: 960px)');
    const classeRecolhido = 'app-menu-recolhido';

    function atualizarControle() {
        const aberto = compacto.matches ? dialogo.open : !raiz.classList.contains(classeRecolhido);
        const rotulo = compacto.matches ? (aberto ? 'Fechar menu' : 'Abrir menu') :
            (aberto ? 'Recolher menu lateral' : 'Expandir menu lateral');
        alternar.setAttribute('aria-expanded', String(aberto));
        alternar.setAttribute('aria-label', rotulo);
        alternar.title = rotulo;
    }

    function ajustarMenu() {
        const usarDialogo = compacto.matches && typeof dialogo.showModal === 'function';
        if (usarDialogo) {
            const focoNoMenu = lateral.contains(document.activeElement);
            dialogo.append(lateral);
            alternar.setAttribute('aria-controls', dialogo.id);
            alternar.hidden = false;
            fechar.hidden = false;
            if (focoNoMenu) alternar.focus();
        } else {
            if (dialogo.open) dialogo.close();
            posicao.append(lateral);
            alternar.setAttribute('aria-controls', lateral.id);
            alternar.hidden = compacto.matches;
            fechar.hidden = true;
        }
        atualizarControle();
    }

    alternar.addEventListener('click', () => {
        if (compacto.matches) {
            dialogo.showModal();
            (lateral.querySelector('[aria-current]') || fechar).focus();
        } else {
            const recolhido = raiz.classList.toggle(classeRecolhido);
            try {
                localStorage.setItem(raiz.dataset.preferenciaMenu, recolhido ? '1' : '0');
            } catch { /* Preferência indisponível. */ }
        }
        atualizarControle();
    });
    fechar.addEventListener('click', () => dialogo.close());
    dialogo.addEventListener('click', evento => {
        if (evento.target === dialogo) dialogo.close();
    });
    dialogo.addEventListener('close', () => {
        atualizarControle();
        if (compacto.matches && !dialogo.open) alternar.focus();
    });
    compacto.addEventListener('change', ajustarMenu);
    window.addEventListener('pageshow', evento => {
        if (evento.persisted) atualizarControle();
    });
    ajustarMenu();
})();
