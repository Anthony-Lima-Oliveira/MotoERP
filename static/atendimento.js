const mensagens = document.getElementById('mensagens');
if (mensagens) mensagens.scrollTop = mensagens.scrollHeight;

for (const formulario of document.querySelectorAll('[data-central-envio]')) {
    const botao = formulario.querySelector('button[type="submit"]');
    const progresso = formulario.querySelector('[data-central-progresso]');

    formulario.addEventListener('submit', evento => {
        if (botao.disabled) {
            evento.preventDefault();
            return;
        }

        botao.disabled = true;
        progresso.textContent = formulario.dataset.centralEnvio;
    });

    window.addEventListener('pageshow', () => {
        botao.disabled = false;
        progresso.textContent = '';
    });
}
