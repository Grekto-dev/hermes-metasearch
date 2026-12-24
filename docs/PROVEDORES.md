# Provedores, cotas e chaves

Situação verificada nesta máquina em 24/12/2026. As cotas são dos provedores e podem mudar; `hermes metasearch status` mostra o uso real.

## Em uso, sem chave

| Provedor | Papel | Limite gratuito |
| --- | --- | --- |
| Exa | melhor ordenação isolada; peso 2 | camada anônima; limita rajadas (≈10 buscas em 20 s) |
| Parallel | índice próprio, trechos longos | camada anônima; limite por hora |
| Perplexity Search | cobertura ampla, filtro por domínio (passagem oficial) | gratuito com o login Nous já feito no Hermes; 200 por janela |
| Keenable | o mais rápido; muito bom em imprensa brasileira | camada anônima por IP; limite por hora |
| SearXNG local | DuckDuckGo, Yahoo, Bing News; sem cota própria | os buscadores limitam rajadas |
| OpenAlex | artigos, com DOI e citações | ≈100 buscas/dia |
| Semantic Scholar, Europe PMC, arXiv | artigos | abertos; o primeiro recusa com frequência sem chave |
| Stack Exchange, GitHub, Wikipédia | camada profunda | 300/dia; 10/min; aberta |

## Chaves opcionais e gratuitas

Nenhuma é necessária. Para acrescentar, crie a conta no site, ponha a chave no `.env` do Hermes (`hermes config env-path` mostra onde) e pronto.
Em ordem de utilidade:

| Variável | Ganho | Onde |
| --- | --- | --- |
| `EXA_API_KEY` | troca o limite de rajada anônimo por 10 buscas/s no índice mais valioso; US$ 10 de crédito por mês, cerca de 1 400 buscas (US$ 7 por mil). Sem crédito, o Exa recusa e a pesquisa segue com os outros | dashboard.exa.ai |
| `KEENABLE_API_KEY` | 100 000 requisições/mês em vez de limite por hora | app.keenable.ai |
| `TAVILY_API_KEY` | mais um índice geral; 1 000 créditos/mês (o sistema distribui ao longo do mês) | app.tavily.com |
| `TINYFISH_API_KEY` | mais um índice e um leitor de páginas. Os termos permitem treinar com os dados enviados | agent.tinyfish.ai |
| `OPENALEX_API_KEY` | de ≈100 para ≈1 000 buscas/dia | openalex.org |
| `SEMANTIC_SCHOLAR_API_KEY` | respostas estáveis | semanticscholar.org |
| `BRAVE_SEARCH_API_KEY` | mais um índice; exige cartão, por isso fica por último | brave.com/search/api |

Os adaptadores de TinyFish, Tavily e Brave seguem a documentação, mas **não foram testados ao vivo**, por falta de chave.

## Descartados

| Provedor | Motivo |
| --- | --- |
| Tavily e Firecrawl sem chave | recusaram o IP desta conexão (429 e 403) |
| Google, Brave, Qwant, Startpage e Mojeek pelo SearXNG | CAPTCHA ou acesso negado; o sistema não contorna proteções |
| LexML | página de verificação contra robôs (documentos dele chegam pelos outros índices) |
| Google Notícias RSS, GDELT | bloqueio ou limite imediato |
| Perplexity direto, Exa e Parallel pagos | custo |

## Privacidade

As perguntas e os endereços lidos vão a esses serviços. Nome, e-mail e conteúdo da conversa não vão. O auxiliar e o SearXNG só atendem
nesta máquina e não registram consultas. A biblioteca dos modelos (onnxruntime) envia telemetria à Microsoft por padrão; aqui ela é desligada. O histórico de uso guarda contagens; o cache de respostas expira.
