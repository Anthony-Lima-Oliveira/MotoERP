const graficoDashboard = document.querySelector('[data-dashboard-grafico]');

if (graficoDashboard) {
    const dias = Array.from(graficoDashboard.querySelectorAll('.dashboard-dia'));
    const leitura = graficoDashboard.querySelector('[data-dashboard-leitura]');
    let selecionado = dias.length - 1;

    function selecionar(indice) {
        dias[selecionado].tabIndex = -1;
        dias[selecionado].setAttribute('aria-pressed', 'false');
        selecionado = indice;
        dias[indice].tabIndex = 0;
        dias[indice].setAttribute('aria-pressed', 'true');
        leitura.textContent = dias[indice].getAttribute('aria-label');
    }

    dias.forEach((dia, indice) => {
        dia.disabled = false;
        dia.tabIndex = indice === selecionado ? 0 : -1;
        dia.addEventListener('click', () => selecionar(indice));
        dia.addEventListener('keydown', evento => {
            const destino = {
                ArrowLeft: Math.max(0, indice - 1),
                ArrowRight: Math.min(dias.length - 1, indice + 1),
                Home: 0,
                End: dias.length - 1,
            }[evento.key];
            if (destino === undefined) return;
            evento.preventDefault();
            selecionar(destino);
            dias[destino].focus();
        });
    });
}
