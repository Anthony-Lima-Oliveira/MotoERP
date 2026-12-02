const mensagens = document.getElementById('mensagens');
if (mensagens) mensagens.scrollTop = mensagens.scrollHeight;
const analise = document.getElementById('analise');
if (analise) analise.addEventListener('submit', () => {
    analise.querySelector('button').disabled = true;
    document.getElementById('espera').hidden = false;
});
const confirmar = document.getElementById('confirmar');
if (confirmar) confirmar.addEventListener('submit', () => {
    confirmar.querySelector('button').disabled = true;
});

const respostaHumana = document.getElementById('resposta-humana');
if (respostaHumana) respostaHumana.addEventListener('submit', () => {
    respostaHumana.querySelector('button').disabled = true;
});
