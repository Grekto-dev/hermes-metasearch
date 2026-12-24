# Arquitetura

## Encaixe no Hermes

O Hermes despacha `web_search` e `web_extract` para um `WebSearchProvider` escolhido na configuração. O plugin registra o provedor
`metasearch` pelo SDK público e mais nada precisa saber que ele existe. Continuam valendo, por serem do Hermes: o bloqueio de
endereços privados, a política de sites, o corte e o armazenamento de páginas longas e o cache da ferramenta.

Um único ponto usa código interno do Hermes: a leitura do login Nous, que dá acesso gratuito ao Perplexity. Está isolado; se uma
atualização o mudar, o Perplexity sai da busca e o resto continua.

| Módulo | Papel |
| --- | --- |
| `__init__.py` | provedor, ferramenta `web_research`, comandos de terminal |
| `metasearch/planner.py` | idioma, tema, atualidade, camada, operadores (`site:`, `-site:`, aspas), reformulações |
| `metasearch/providers.py` | um adaptador por índice; tabela `SPECS` com peso, família e cota |
| `metasearch/engine.py` | disparo paralelo, prazos, avaliação de lacunas, novas rodadas |
| `metasearch/fusion.py` | identidade de documentos, fusão, deduplicação, diversidade |
| `metasearch/authority.py` | tipo da fonte (oficial, acadêmica, imprensa…) |
| `metasearch/ledger.py` | uso, cotas, pausas e cache em SQLite |
| `metasearch/extract.py` | leitura de páginas em cascata |
| `metasearch/research.py` | pesquisa em profundidade e escolha de trechos |
| `metasearch/local.py` | instala, inicia e remove os serviços locais (`hermes metasearch setup`) |
| `sidecar/launcher.py` | mantém os serviços no ar onde não há systemd (Windows, contêiner) |
| `sidecar/server.py` | auxiliar local: embeddings, reclassificador e leitura de HTML/PDF |

## Uma busca, passo a passo

1. **Plano.** Regras, sem chamar modelo de linguagem. Temas jurídico, acadêmico, de saúde, técnico e de notícias acrescentam índices
   próprios e, em português, uma passagem restrita a fontes primárias (Planalto, tribunais, SciELO, agências).
2. **Camada.**

   | Camada | Quando | Índices | Rodadas |
   | --- | --- | --- | --- |
   | `quick` | navegação, uma ou duas palavras | os 3 mais rápidos disponíveis | 1 |
   | `standard` | padrão | 4 gerais + SearXNG + os do tema + passagem oficial | até 2 |
   | `deep` | comparações, panoramas, revisões, `web_research` | o mesmo + reformulações em chamadas separadas + mais índices do tema | até 3 |

3. **Disparo.** Todos em paralelo. Passado o prazo curto, basta que índices suficientes tenham respondido; os lentos ficam de fora.
4. **Fusão.** Cada família de índice vota conforme a posição do documento: `peso / (3 + posição)`. Votos de listas laterais (reformulações,
   passagem oficial) valem metade. Assim a pergunta original decide a ordem e as listas laterais ampliam o alcance.
5. **Deduplicação.** URL normalizada, DOI e arXiv; mesmo texto por sequências de palavras; mesmo sentido por embeddings. A cópia some, a
   fonte primária fica à frente e os outros endereços vão em `also_at`. Veículos diferentes sobre o mesmo fato **não** são fundidos:
   são confirmação independente.
6. **Diversidade.** Pequeno desconto por repetir o site ou a mesma história. Atualidade só pesa quando a pergunta pede.
7. **Lacunas.** Poucos resultados relevantes, poucas fontes independentes, nada recente ou nenhuma fonte primária disparam outra rodada, com
   termos colhidos dos melhores resultados. O que persistir vai em `search.gaps`, para o agente saber o que falta.

Cada resultado leva `url`, `published`, `source_type`, `found_by` e `also_at`; os acadêmicos, também DOI, citações e cópia aberta.

## Leitura de páginas

Primeiro esta máquina, sem gastar cota: busca pelo canal seguro do Hermes, com cada redirecionamento verificado de novo, e extração do
texto (HTML ou PDF). Se vier vazio ou uma barreira contra robôs, tenta os leitores gratuitos (Keenable, depois Parallel e Exa, que dividem a cota com a busca)
e fica com o melhor texto.
O sistema não resolve CAPTCHA nem contorna bloqueios.

## Decisões tomadas pela medição

- **O reclassificador local não ordena.** Era o plano inicial, com 60% do peso, e perdia para o Exa isolado (nDCG 0,61 contra 0,78). Três
  reclassificadores e dois modelos em GPU foram testados; nenhum melhorou a fusão por posição. O mMiniLM ficou para o que faz bem: escolher
  trechos na `web_research` e apontar lacunas.
- **O que a fusão ponderada rende.** No teste final ela empatou em relevância com um rodízio simples entre os buscadores e trouxe mais sites
  úteis distintos. O ganho sobre um buscador isolado vem de consultar vários. Ver [RESULTADOS](RESULTADOS.md).
- **Consulta direta, sem "objetivo".** Instruir o Exa a preferir fontes primárias baixou o nDCG de 0,78 para 0,68, embora trouxesse mais
  delas. Essa variante só entra na camada profunda, como lista lateral.
- **Reformulações em chamadas separadas.** Misturadas à consulta principal, pioravam a ordem do Parallel e do Perplexity.
- **Ferramenta em conjunto próprio.** Registrá-la no conjunto `web` faria o Hermes retirar a busca nativa ao desativar o plugin.
