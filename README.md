<div align="center">

<img src="static/logo.png" width="350"/>

#  MotoERP

### Sistema ERP para gerenciamento de estoque de peças e produtos para motocicletas.

![Python](https://img.shields.io/badge/Python-3.11-blue?style=for-the-badge&logo=python)
![Flask](https://img.shields.io/badge/Flask-Web%20Framework-black?style=for-the-badge&logo=flask)
![SQLite](https://img.shields.io/badge/SQLite-Database-003B57?style=for-the-badge&logo=sqlite)
![HTML](https://img.shields.io/badge/HTML5-orange?style=for-the-badge&logo=html5)
![CSS](https://img.shields.io/badge/CSS3-blue?style=for-the-badge&logo=css3)

</div>

---

#  Sobre

O **MotoERP** é um sistema de gerenciamento de estoque desenvolvido em **Python** utilizando **Flask**.

O projeto foi criado com o objetivo de simular um sistema ERP utilizado em lojas de peças para motocicletas, permitindo o cadastro de produtos, movimentação de estoque e geração de relatórios.

Além de reforçar conhecimentos em desenvolvimento web, este projeto permitiu aplicar conceitos de:

- Programação Orientada a Objetos
- CRUD
- Banco de Dados
- Flask
- SQLite
- HTML
- CSS

---

#  Funcionalidades

- 🔐 Login de usuários
- 📦 Cadastro de produtos
- ➕ Entrada de estoque
- ➖ Saída de estoque
- 📊 Relatório de estoque
- 💰 Cálculo automático do valor total do estoque
- 🗑️ Exclusão de produtos
- 💾 Banco de dados SQLite

---

#  Tecnologias

- Python
- Flask
- SQLite
- HTML5
- CSS3

---

#  Estrutura

```
MotoERP
│
├── static/
│   ├── logo.png
│   └── style.css
│
├── templates/
│   ├── login.html
│   ├── home.html
│   ├── produtos.html
│   └── relatorio_estoque.html
│
├── app.py
├── database.py
├── produto.py
├── usuario.py
├── README.md
└── requirements.txt
```

---

#  Como executar

Clone o projeto

```bash
git clone https://github.com/SEU-USUARIO/MotoERP.git
```

Entre na pasta

```bash
cd MotoERP
```

Instale as dependências

```bash
pip install flask
```

## Iniciar o MotoERP

Com o banco preparado, execute na pasta do projeto.

```powershell
py app.py
```

Abra [http://127.0.0.1:5000](http://127.0.0.1:5000). O caminho padrão é o
`erp.db` ao lado de `database.py`, mesmo ao chamar o script de outra pasta.
Para usar outro arquivo, defina `MOTOERP_DB` com o caminho absoluto antes
de preparar e iniciar. Use o mesmo destino para gerenciar usuários.

## Preparar um banco novo ou migrar um existente

Se faltar o banco, uma atualização do esquema ou os usuários iniciais, o
servidor para antes de gravar. Confira o destino. Para migrar um banco
existente, feche as instâncias do MotoERP, valide o backup e obtenha
autorização antes de executar o comando de preparação.

```powershell
py app.py --preparar-banco
```

O comando cria as tabelas ou aplica as migrações previstas e termina sem
iniciar o servidor. Se a tabela de usuários estiver vazia, guarde as senhas
iniciais exibidas uma única vez. Em seguida, execute `py app.py`.

Importar `app` registra as rotas sem abrir o SQLite ou criar a chave de sessão.
Para WSGI, use `app:inicializar()`. Servir o objeto importado sem inicialização
retorna HTTP 503. O servidor usa o caminho validado até a próxima inicialização.
Na inicialização operacional, após validar o banco, o MotoERP carrega ou gera
a chave e recupera mensagens pendentes do WhatsApp quando há número e
operador configurados. Um banco com recuperação pendente deve ser verificado
antes de prosseguir. Preserve os arquivos auxiliares do SQLite.

## Integridade referencial

O MotoERP ativa e confere as chaves estrangeiras em cada conexão SQLite.
O início operacional usa uma transação de leitura com os bloqueios do SQLite.
Ele confere as nove referências previstas e procura registros órfãos antes de
criar a chave de sessão ou recuperar mensagens. A preparação explícita repete
essas verificações antes de confirmar a transação.

Se houver divergência de chaves ou registros órfãos, interrompa a operação e
investigue em uma cópia isolada. A ativação por si só dispensa migração.
O MotoERP usa o modo de journal padrão do SQLite. Se detectar modo WAL ou
arquivos auxiliares pendentes, interrompe o início e a preparação para evitar
gravações durante a validação. Feche as instâncias e verifique o banco e o
backup. Preserve os arquivos auxiliares junto ao banco.
Durante a preparação, mantenha os outros processos fechados. Uma mudança
externa para WAL entre a validação e a abertura de escrita pode criar arquivos
auxiliares. O MotoERP confere o modo novamente antes de alterar o esquema.

O administrador pode excluir produtos sem reservas ativas e sem movimentações.
Uma movimentação de entrada ou saída protege o cadastro mesmo após o saldo
chegar a zero. Finalizar um pedido registra uma saída e mantém essa proteção.

## Homologação local do WhatsApp (5B.3A)

Use o PowerShell na raiz do repositório. A pasta `MotoERP-Homologacao`
fica ao lado dele. Para uma instalação nova, prepare o ambiente uma vez.

```powershell
py -3.14 -m venv ..\MotoERP-Homologacao\venv
..\MotoERP-Homologacao\venv\Scripts\python.exe -m pip --require-virtualenv install -r requirements-homologacao.txt
New-Item -ItemType Directory -Path ..\MotoERP-Homologacao\dados
```

Em dois terminais exclusivos de homologação, defina o destino e o operador.
As variáveis valem apenas para a sessão atual. Feche esses terminais ao terminar.

```powershell
$pythonTeste = '..\MotoERP-Homologacao\venv\Scripts\python.exe'
$env:MOTOERP_SQLITE_TEST_ROOT = (Resolve-Path ..\MotoERP-Homologacao\dados).Path
$env:MOTOERP_DB = Join-Path $env:MOTOERP_SQLITE_TEST_ROOT 'whatsapp_homologacao.db'
$env:WHATSAPP_OPERADOR = 'operador'
```

No primeiro terminal, com os servidores parados, escolha uma senha fictícia
de pelo menos oito caracteres iniciada por `teste-`. Guarde-a para o login.
Para criar um banco novo com apenas o operador, use `preparar`. Esse comando
recusa um banco existente. Se o banco já foi preparado e a senha descartável
não estiver disponível, use `senha` para trocar apenas a senha do operador.

```powershell
$acao = Read-Host 'preparar (banco novo) ou senha (operador existente)'
if ($acao -cnotin 'preparar', 'senha') { throw 'Ação inválida' }
$senhaTeste = Read-Host 'Senha fictícia' -AsSecureString
$env:MOTOERP_SENHA_TESTE = [System.Net.NetworkCredential]::new('', $senhaTeste).Password
try { & $pythonTeste -B homologacao.py $acao } finally { $env:MOTOERP_SENHA_TESTE = $null }
```

No primeiro terminal, execute `& $pythonTeste -B homologacao.py central`.
Acesse [a Central local](http://127.0.0.1:8090/atendimento) com o operador
de teste. O cookie tem nome próprio e a chave de sessão muda a cada início.

No segundo terminal, use somente dados fictícios. O prefixo `teste-` evita
usar por engano os IDs numéricos da conta oficial.

```powershell
$env:WHATSAPP_WABA_ID = 'teste-conta'
$env:WHATSAPP_PHONE_NUMBER_ID = 'teste-numero'
$env:WHATSAPP_VERIFY_TOKEN = 'teste-' + [guid]::NewGuid().ToString('N')
$env:WHATSAPP_APP_SECRET = 'teste-' + [guid]::NewGuid().ToString('N')
& $pythonTeste -B homologacao.py receptor
```

O receptor atende somente `GET` e `POST` em
`http://127.0.0.1:8091/webhooks/whatsapp`. O GET verifica o desafio.
O POST exige a assinatura HMAC-SHA256 sobre os bytes originais, inclusive
em testes. Atualize a Central para ver o histórico em modo de leitura.
Encerre cada processo com Ctrl+C. Mantenha ambos sem túnel nesta fase.

## Testes

O executor Python usa bancos temporários protegidos, inclusive nos
subprocessos. A suíte inclui dois servidores Waitress em portas locais
temporárias e testa a entrega até o HTML autenticado da Central.
Use o ambiente virtual acima na pasta do projeto.

```powershell
..\MotoERP-Homologacao\venv\Scripts\python.exe -B tests/isolamento_sqlite.py
node --test tests/test_acabamento_navegacao.mjs tests/test_vendas_navegacao.mjs
```

---

# 📸 Demonstração

## Login

<img src="screenshots/login.png" width="800">

---

## Tela Inicial

<img src="screenshots/home.png" width="800">

---

## Cadastro de Produtos

<img src="screenshots/produtos.png" width="800">

---

## Relatório

<img src="screenshots/relatorio.png" width="800">

---

#  Objetivo

Este projeto foi desenvolvido para colocar em prática conhecimentos adquiridos durante a graduação em Engenharia da Computação, explorando o desenvolvimento de aplicações web com Python e Flask.

---

#  Melhorias Futuras

- Editar produtos
- Pesquisa de produtos
- Dashboard com gráficos
- Exportação para PDF
- Controle de permissões
- Cadastro de usuários
- Banco de dados MySQL/PostgreSQL
- Deploy na nuvem

---

#  Autor

### Anthony Lima

Estudante de Engenharia da Computação

- GitHub: https://github.com/Anthony-Lima-Oliveira
- LinkedIn: https://linkedin.com/in/anthony-lima-de-oliveira-3312a1300/

---

<div align="center">

###  Se gostou do projeto, deixe uma estrela no repositório!

</div>
