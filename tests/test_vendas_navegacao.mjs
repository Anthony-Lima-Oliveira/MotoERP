import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const codigo = readFileSync(new URL('../static/vendas.js', import.meta.url), 'utf8');

function abrirFormulario() {
    const form = new EventTarget();
    const confirmar = {};
    const total = {};
    const quantidade = { value: '1', removeAttribute() {} };
    const campos = {
        select: { value: 'pastilha', selectedOptions: [{ dataset: { preco: '3590', disponivel: '7' } }] },
        '[name=quantidade]': quantidade,
        '[name=preco_visto]': {},
        '[data-saldo]': {},
        '[data-subtotal]': {},
        '[data-erro-quantidade]': {},
    };
    const linha = { cloneNode() { return {}; }, querySelector: seletor => campos[seletor] };
    const lista = Object.assign(new EventTarget(), {
        firstElementChild: linha,
        children: [linha],
        querySelectorAll: () => [],
    });
    const controles = {
        'form-venda': form,
        'venda-itens': lista,
        'venda-confirmar': confirmar,
        'venda-adicionar': new EventTarget(),
        'venda-status': {},
        'venda-alerta': {},
        'venda-total': total,
    };
    const window = new EventTarget();
    let recargas = 0;
    window.location = { reload() { recargas++; } };
    const document = { getElementById: id => controles[id] };
    runInNewContext(codigo, { window, document });
    return {
        form, confirmar, total, quantidade, lista,
        get recargas() { return recargas; },
        exibir(persisted) {
            window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted }));
        },
    };
}

test('recarrega o formulário enviado somente ao restaurá-lo do cache', () => {
    const tela = abrirFormulario();
    assert.equal(tela.form.dispatchEvent(new Event('submit', { cancelable: true })), true);
    tela.exibir(false);
    assert.equal(tela.recargas, 0);

    tela.exibir(true);
    assert.equal(tela.recargas, 1);
    assert.equal(tela.confirmar.disabled, true);
});

test('preserva o rascunho ao restaurar um formulário que não foi enviado', () => {
    const tela = abrirFormulario();
    tela.quantidade.value = '2';
    tela.lista.dispatchEvent(new Event('input'));

    tela.exibir(true);
    assert.equal(tela.recargas, 0);
    assert.equal(tela.quantidade.value, '2');
    assert.equal(tela.total.textContent.replace(/\s/g, ' '), 'R$ 71,80');
    assert.equal(tela.confirmar.disabled, false);
});
