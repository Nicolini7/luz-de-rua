# Luz de Rua

Uma escola de fotografia oferece três oficinas. O visitante escolhe uma delas, informa nome e e-mail e acompanha o pagamento da inscrição. Cada pedido corresponde a uma vaga. A API calcula o preço e registra o pedido antes de abrir o checkout Pix da **Pagsmile**.

Solução independente para o [desafio Full Stack Júnior](https://github.com/juntosefaz/Testevagajunior/blob/main/README.md). A aplicação roda localmente. O modo de demonstração permite percorrer a experiência completa com dados fictícios. O modo sandbox usa o checkout hospedado pela Pagsmile e exige credenciais de teste próprias.

## Executar no Windows

Com Python 3.11 ou superior instalado, execute `iniciar.cmd` e abra [a aplicação](http://127.0.0.1:8000). O atalho cria o ambiente Python em `%LOCALAPPDATA%\LuzDeRua\venv` e instala as dependências. O primeiro uso precisa de internet. Encerre o servidor com Ctrl+C.

**Para conferir em dois minutos**, escolha “Luz natural na cidade” por R$ 89,00. Inscreva-se como “Ana Teste”, com o e-mail `ana@example.org`. Na tela de detalhes, clique em **Simular aprovação**. Recarregue a página e abra **Minhas inscrições** para ver o pagamento confirmado. Uma segunda inscrição permite experimentar **Simular recusa**. Os botões de simulação aparecem apenas no modo de demonstração.

### Terminal ou Docker

Na raiz do repositório, crie e ative um ambiente virtual. Em Linux e macOS, com Python 3.11 ou superior:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Ou use Docker com o plugin Compose:

```bash
docker compose up --build --wait
```

A aplicação fica em [127.0.0.1:8000](http://127.0.0.1:8000). A [referência local da API](http://127.0.0.1:8000/docs) agrupa as operações, e o [contrato OpenAPI](http://127.0.0.1:8000/openapi.json) pode ser importado em um cliente HTTP. O Compose guarda o banco em um volume nomeado. `docker compose down` encerra o serviço e preserva as inscrições.

## Configuração do sandbox

1. Copie `.env.example` para `.env` na raiz. No PowerShell, use `Copy-Item .env.example .env`. Em Linux/macOS, use `cp .env.example .env`.
2. Configure os campos abaixo com os valores de homologação do painel da Pagsmile. Para receber webhooks, use um endereço HTTPS seu, acessível ao gateway, que encaminhe a rota de notificações para a aplicação.
3. Reinicie o servidor. Em Docker, execute novamente `docker compose up -d`. No formulário, confira a indicação de sandbox. Crie uma inscrição com dados fictícios e abra o checkout de teste. Para consultar o resultado, volte aos detalhes e clique em **Atualizar status**.

| Variável | Uso |
| --- | --- |
| `PAYMENT_MODE` | `demo` por padrão. Use `sandbox` para comunicar com a Pagsmile. |
| `PAGSMILE_APP_ID` | Identificador da sua aplicação de testes. |
| `PAGSMILE_SECURITY_KEY` | Chave secreta da aplicação de testes. Usada pelo servidor para autenticar requisições. |
| `PAGSMILE_NOTIFY_URL` | URL HTTPS completa que termina em `/api/webhooks/pagsmile`. Obrigatória para criar o checkout em sandbox. |
| `PAGSMILE_WEBHOOK_SECRET` | Preencha se o painel fornecer uma chave distinta para notificações. O padrão é a chave da aplicação. |
| `DATABASE_PATH` | Caminho do banco local. O padrão é `data/payments.sqlite3`. O Compose usa o volume `payments`. |
| `COOKIE_SECURE` | Use `1` quando o acesso for exclusivamente por HTTPS. O padrão local é `0`. |

O arquivo `.env`, os bancos locais e os ambientes virtuais estão excluídos do Git e do contexto de construção da imagem. Apenas o servidor recebe as chaves. O navegador recebe a URL temporária do checkout. Se o modo sandbox estiver sem credenciais, o formulário informa o problema.

## Como o pagamento funciona

1. A vitrine consulta as oficinas e abre uma sessão anônima por cookie `HttpOnly`. O preço vem do catálogo do servidor e é armazenado em centavos.
2. O navegador envia a oficina, os dados do visitante e uma chave de idempotência. Antes da chamada externa, a API grava a referência e o estado inicial em SQLite. Uma restrição única protege a mesma compra contra duplo clique, repetição de requisição e envios simultâneos.
3. Em sandbox, o servidor autentica por HTTP Basic sobre TLS e envia `POST /trade/create` a `gateway-test.pagsmile.com`, com método Pix, moeda BRL e a referência do pedido em `out_trade_no`. O visitante segue para o checkout de testes. [Criação do checkout](https://docs.pagsmile.com/reference/payin/checkout-page/general)
4. **Atualizar status** consulta `POST /trade/query` com a mesma referência. A API verifica identificadores, moeda e valor antes de confirmar o pagamento. Se a resposta da criação se perder, o pedido continua consultável no histórico. [Consulta da transação](https://docs.pagsmile.com/reference/payin/payin-detail)
5. O webhook verifica a assinatura HMAC-SHA256 sobre os bytes originais, o identificador da aplicação e uma tolerância de cinco minutos no cabeçalho. Uma notificação válida dispara nova consulta ao gateway. A confirmação vem dessa consulta e é persistida de forma transacional. [Notificações](https://docs.pagsmile.com/reference/payin/notification) · [Assinatura](https://docs.pagsmile.com/reference/payin/notification/security)

Uma inscrição pode aguardar o pagamento, ser confirmada, recusada, cancelada, expirada ou reembolsada. O estado “Em processamento” indica que ainda falta confirmação do provedor. O histórico pertence à sessão, válida por 30 dias naquele navegador. Apagar os cookies encerra o acesso a esse histórico. O banco guarda um resumo criptográfico para identificar reenvios, sem armazenar nome e e-mail em texto claro.

## API

Inicie a sessão com `GET /api/config` no cliente HTTP e preserve o cookie nas chamadas seguintes.

| Método | Caminho | Resultado |
| --- | --- | --- |
| GET | `/api/config` | Modo, gateway e cookie de sessão |
| GET | `/api/workshops` | Catálogo e preços em centavos |
| POST | `/api/payments` | Cria inscrição com cabeçalho `Idempotency-Key` (UUID v4) |
| GET | `/api/payments` | Histórico da sessão, do mais recente ao mais antigo |
| GET | `/api/payments/{id}` | Detalhes e último estado persistido |
| POST | `/api/payments/{id}/refresh` | Consulta o estado junto ao gateway em sandbox |
| POST | `/api/payments/{id}/simulate` | Em demonstração, aplica `{"status":"paid"}` ou `{"status":"failed"}` |
| POST | `/api/webhooks/pagsmile` | Recebe notificação assinada de sandbox |
| GET | `/healthz` | Verifica se a API consegue consultar o banco |

Exemplo de corpo de criação:

```json
{
  "workshop_id": "luz-natural",
  "customer_name": "Ana Teste",
  "customer_email": "ana@example.org"
}
```

A criação pode responder `201` para um novo registro, `202` para um resultado incerto ou `200` ao repetir a mesma requisição. Reutilizar uma chave com conteúdo diferente retorna `409`. Dados inválidos recebem `422`. O campo `status` no corpo indica o resultado do pagamento.

## Testes e validação

Em um ambiente Python ativado na raiz do projeto:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

A suíte exercita persistência, idempotência sob concorrência, validação de preço e moeda, isolamento entre sessões, resultados ambíguos, notificações repetidas e transições de estado. Os testes de contrato interceptam o transporte HTTP para conferir a requisição enviada e devolver respostas representativas da Pagsmile. O workflow `Testes e contêiner` executa a suíte no Linux e verifica a vitrine servida pelo Docker Compose.

**Validação externa pendente.** Os endpoints oficiais de criação e consulta foram alcançados e devolveram o código comercial `40001` para as chamadas sem autenticação. A comprovação de uma transação criada e consultada pela Pagsmile depende de credenciais próprias. O teste abaixo cria uma cobrança fictícia de R$ 29,00 e confere o mesmo identificador, valor, moeda e estado na consulta. Com o `.env` de sandbox configurado, execute no PowerShell:

```powershell
$env:RUN_PAGSMILE_SANDBOX = "1"
python -m pytest -q tests/test_gateway.py -k test_create_and_query_the_same_sandbox_payment
Remove-Item Env:RUN_PAGSMILE_SANDBOX
```

## Tecnologias e organização

Python, FastAPI, Pydantic, HTTPX e SQLite no backend. HTML, CSS e JavaScript nativos no frontend, com fontes e imagens locais. A mesma aplicação serve a interface e a API. Isso permite testar a sessão, o catálogo e a compra com um único processo.

| Arquivo | Responsabilidade |
| --- | --- |
| `app/main.py` | Rotas, autorização por sessão e coordenação do pagamento |
| `app/models.py` | Catálogo, valores e contratos de entrada e saída |
| `app/database.py` | Transações SQLite, histórico e controle das mudanças de estado |
| `app/gateway.py` | Adaptador Pagsmile e simulador de demonstração |
| `app/static/` | Vitrine, formulário e acompanhamento da inscrição |
| `tests/` | Testes da API, do contrato do gateway e teste remoto opcional |

O [prompt da galeria fotográfica](docs/design/prompt-galeria.md) descreve o componente da vitrine. O [relatório de segurança](docs/security-audit/relatorio-auditoria-seguranca.pdf) registra o escopo revisado, as correções e seus testes. Para recriar o relatório em um ambiente virtual com ReportLab, execute `python docs/security-audit/gerar_relatorio.py`.

## Uso de inteligência artificial

O OpenAI Codex auxiliou na concepção das oficinas, na implementação da interface, da API e do checkout, na documentação e na auditoria. O OpenAI Image Generation gerou as três fotografias ilustrativas. Para verificar a implementação, o Codex comparou o adaptador com a documentação da Pagsmile, executou testes com SQLite e percorreu a inscrição em navegador. A revisão pessoal do candidato está pendente.

## Sugestões de melhoria

- Permitir escolher data e turma. Quando duas pessoas disputarem a última vaga, reservar a capacidade por um prazo e liberá-la se o Pix expirar.
- Permitir recuperar o histórico em outro dispositivo por um link de acesso enviado ao e-mail do participante.
- Processar notificações em uma fila durável, com reconciliação periódica dos pedidos pendentes. Isso reduz a dependência da consulta manual durante uma indisponibilidade do gateway.
