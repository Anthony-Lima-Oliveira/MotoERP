import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

function executarScript(tela, window, elementos, contexto = {}) {
    const template = readFileSync(new URL(`../templates/${tela}.html`, import.meta.url), 'utf8');
    const codigo = template.match(/<script>([\s\S]*?)<\/script>/)[1];
    const document = { getElementById: id => elementos[id] };
    runInNewContext(codigo, { window, document, ...contexto });
}

test('aplica a preferência do menu no documento inicial e ao restaurá-lo do cache', () => {
    const window = new EventTarget();
    const classes = new Set();
    const documentElement = {
        dataset: { preferenciaMenu: 'motoerp.menu-recolhido' },
        classList: {
            add: classe => classes.add(classe),
            toggle(classe, ativa) { if (ativa) classes.add(classe); else classes.delete(classe); },
        },
    };
    let preferencia = '1';
    executarScript('base', window, {}, {
        document: { documentElement }, localStorage: { getItem: () => preferencia },
    });
    assert.equal(classes.has('app-menu-recolhido'), true);
    preferencia = '0';
    window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    assert.equal(classes.has('app-menu-recolhido'), false);
});

function abrirAssistente() {
    const window = new EventTarget();
    const analisar = { disabled: false };
    const reservar = { disabled: false };
    const espera = { hidden: true };
    const analise = new EventTarget();
    const reiniciar = new EventTarget();
    const mensagem = { value: 'Tem filtro?' };
    const confirmar = Object.assign(new EventTarget(), { querySelector: () => reservar });
    let recargas = 0;
    window.location = { reload() { recargas++; } };
    executarScript('assistente', window, { mensagens: {}, analisar, espera, analise, confirmar, reiniciar, mensagem });
    return {
        analisar, reservar, analise, confirmar, espera, reiniciar, mensagem,
        get recargas() { return recargas; },
        voltar(persisted) {
            window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted }));
        },
    };
}

test('atualiza a conversa restaurada após enviar mensagem ou confirmar proposta', () => {
    for (const [formulario, botao] of [['analise', 'analisar'], ['confirmar', 'reservar']]) {
        const assistente = abrirAssistente();
        assistente[formulario].dispatchEvent(new Event('submit'));
        assert.equal(assistente[botao].disabled, true);
        assistente.voltar(false);
        assert.equal(assistente.recargas, 0);
        assistente.voltar(true);
        assert.equal(assistente.recargas, 1);
    }
});

test('atualiza a conversa anterior quando o navegador a restaura após reiniciar', () => {
    const assistente = abrirAssistente();
    assistente.reiniciar.dispatchEvent(new Event('submit'));
    assistente.voltar(true);
    assert.equal(assistente.recargas, 1);
});

test('preserva o rascunho do Assistente ao voltar sem ter enviado', () => {
    const assistente = abrirAssistente();
    assistente.voltar(true);
    assert.equal(assistente.recargas, 0);
    assert.equal(assistente.analisar.disabled, false);
    assert.equal(assistente.espera.hidden, true);
    assert.equal(assistente.mensagem.value, 'Tem filtro?');
});

test('mantém na lista o produto marcado durante a busca em Movimentar', () => {
    const busca = new EventTarget();
    const form = new EventTarget();
    const qtd = Object.assign(new EventTarget(), { value: '1' });
    const produto = (nome, checked) => {
        const linha = { dataset: { busca: nome }, hidden: false, scrollIntoView() {} };
        return { name: 'produto_id', checked, linha, closest: () => linha };
    };
    const pastilha = produto('Pastilha', true);
    const capacete = produto('Capacete', false);
    const opcoes = {
        'input[name=produto_id]': [pastilha, capacete],
        '.item-produto': [pastilha.linha, capacete.linha],
    };
    form.querySelectorAll = seletor => opcoes[seletor] ?? [];
    executarScript('movimentar', new EventTarget(), {
        'form-mov': form, 'm-busca': busca, 'm-qtd': qtd, 'resumo-mov': {},
        'btn-registrar': {}, 'sem-resultado': {},
    });

    busca.value = 'Capacete';
    busca.dispatchEvent(new Event('input'));
    assert.equal(pastilha.linha.hidden, false);
    assert.equal(pastilha.checked, true);

    pastilha.checked = false;
    capacete.checked = true;
    const troca = new Event('change');
    Object.defineProperty(troca, 'target', { value: capacete });
    form.dispatchEvent(troca);
    assert.equal(pastilha.linha.hidden, true);
    assert.equal(capacete.linha.hidden, false);
});
