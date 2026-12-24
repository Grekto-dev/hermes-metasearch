# Testes e resultados

Medido nesta máquina em 24/12/2026, com a chave gratuita do Exa e o login Nous configurados.

## Conclusão

- **Contra o melhor buscador isolado (Exa):** o híbrido traz mais resultados úteis entre os dez primeiros (8,8 contra 8,4), melhor ordem no topo
  (nDCG@5 0,76 contra 0,72) e mais sites úteis distintos (7,3 contra 6,2). Na qualidade geral da ordenação (nDCG@10) a vantagem é pequena
  (0,740 contra 0,724) e pode ser acaso.
- **Contra Perplexity, Keenable e SearXNG isolados:** melhor na ordenação, com folga estatística.
- **Contra o Parallel:** à frente em todas as médias, mas só a de sites distintos passa do acaso.
- **Contra um simples rodízio** (o 1º de cada buscador, depois o 2º…, sem repetir URL): **empate em relevância**. O ganho comprovado
  é só o de variedade: 7,3 sites úteis contra 6,1. O rodízio teve, em média, um pouco mais de fontes primárias (3,7 contra 3,4), diferença que também pode ser acaso.
- **Em consultas jurídicas não houve superioridade:** o híbrido ficou perto do Exa (0,65 contra 0,64) e abaixo do rodízio (0,71). São só quatro consultas.
- **O preço:** cerca de 7 chamadas por pergunta em vez de 1, e 1,3 s em vez de 0,7 s.

Ou seja, o ganho vem sobretudo de **consultar vários índices**. A fusão ponderada acrescenta variedade de fontes, mas este teste não mostra que ela
ordene melhor que o rodízio.

## Como foi medido

- **24 consultas reservadas**, que não serviram para nenhum ajuste: 4 jurídicas, 3 científicas, 3 acadêmicas, 4 técnicas, 4 recentes, 3 gerais em
  português e 3 em inglês. Os ajustes usaram outras 10. Nada foi mudado no sistema depois de ver este resultado.
- **Mesmo instante, mesmas respostas:** a lista de cada buscador é a que ele devolveu para a pergunta original dentro da própria busca híbrida.
- **Julgamento cego:** documentos embaralhados, sem indicar a origem, notas de 0 a 3 segundo [RUBRIC.md](../bench/RUBRIC.md). O juiz A avaliou os 1.301
  documentos; o juiz B, outro modelo, reavaliou em outra ordem os 913 que apareceram entre os dez primeiros de algum sistema.
- **Os juízes são modelos de linguagem, não pessoas**, e viram título, endereço, data e trecho, não a página inteira. Mesma nota em 70% dos casos; kappa
  ponderado 0,71; concordância de 88% sobre o documento ser útil (nota 2 ou 3). O juiz B foi mais severo, mas a ordem dos três primeiros sistemas é a mesma nos dois.

## Resultado geral

Média dos dois juízes. nDCG vai de 0 a 1 e premia pôr os melhores documentos primeiro.

| Sistema | nDCG@10 | nDCG@5 | Úteis em 10 | Sites úteis | Fontes primárias úteis | Pior consulta | Latência mediana |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Rodízio simples | **0,745** | 0,760 | 8,7 | 6,1 | **3,7** | 0,50 | — |
| **Híbrido** | 0,740 | **0,761** | **8,8** | **7,3** | 3,4 | 0,45 | 1,3 s |
| Exa | 0,724 | 0,723 | 8,4 | 6,2 | 3,4 | 0,37 | 0,7 s |
| Parallel | 0,693 | 0,717 | 8,2 | 6,2 | 3,1 | 0,19 | 0,7 s |
| Keenable | 0,669 | 0,692 | 8,7 | 7,0 | 2,0 | 0,36 | 0,5 s |
| Perplexity | 0,616 | 0,629 | 7,7 | 5,4 | 3,6 | 0,34 | 0,9 s |
| SearXNG | 0,554 | 0,588 | 6,6 | 5,3 | 1,4 | 0,18 | 0,8 s |

Diferença do híbrido, com intervalo de 95% por reamostragem das consultas. Em **negrito**, as que não incluem o zero.

| Híbrido menos… | nDCG@10 | nDCG@5 | Úteis em 10 | Sites úteis | Fontes primárias |
| --- | --- | --- | --- | --- | --- |
| Exa | +0,015 [−0,018; +0,051] | **+0,038 [+0,004; +0,074]** | **+0,5 [+0,1; +0,8]** | **+1,1 [+0,7; +1,6]** | 0,0 [−0,4; +0,4] |
| Parallel | +0,047 [−0,012; +0,111] | +0,044 [−0,023; +0,114] | +0,6 [−0,2; +1,4] | **+1,2 [+0,4; +2,0]** | +0,3 [−0,3; +0,9] |
| Keenable | **+0,071 [+0,033; +0,109]** | **+0,068 [+0,019; +0,118]** | +0,1 [−0,4; +0,6] | +0,3 [−0,3; +0,9] | **+1,4 [+0,9; +2,1]** |
| Perplexity | **+0,124 [+0,078; +0,174]** | **+0,132 [+0,063; +0,200]** | **+1,1 [+0,4; +1,9]** | **+2,0 [+1,1; +2,9]** | −0,2 [−1,0; +0,5] |
| SearXNG | **+0,185 [+0,125; +0,243]** | **+0,173 [+0,111; +0,235]** | **+2,3 [+1,3; +3,2]** | **+2,0 [+1,1; +2,8]** | **+2,0 [+1,2; +3,0]** |
| Rodízio | −0,005 [−0,039; +0,031] | +0,001 [−0,058; +0,060] | +0,1 [−0,3; +0,5] | **+1,2 [+0,7; +1,8]** | −0,3 [−0,7; +0,2] |

São 30 comparações sem correção: as que passam do zero por pouco, como o nDCG@5 contra o Exa, merecem cautela.

## Por tipo de consulta (nDCG@10)

Com 3 ou 4 consultas por tipo, isto é indício, não prova.

| Tipo | Híbrido | Exa | Rodízio | Melhor isolado |
| --- | --- | --- | --- | --- |
| Jurídico | 0,65 | 0,64 | 0,71 | Parallel 0,66 |
| Científico | 0,84 | 0,83 | 0,77 | Exa 0,83 |
| Acadêmico | 0,74 | 0,73 | 0,72 | Exa 0,73 |
| Técnico | 0,75 | 0,67 | 0,68 | Keenable 0,71 |
| Recente | 0,70 | 0,69 | 0,77 | Parallel 0,74 |
| Geral, português | 0,74 | 0,76 | 0,74 | Exa 0,76 |
| Geral, inglês | 0,82 | 0,81 | 0,84 | Exa 0,81 |

O melhor buscador isolado muda de consulta para consulta: Exa em 12, Parallel em 7, Keenable em 3, SearXNG em 2. Exa e Parallel têm em comum só 2 dos
dez primeiros resultados, em média.

**Amplitude.** Uma busca híbrida reúne em média 54 documentos, dos quais 39 úteis segundo o juiz A. A lista de dez do Exa tem 8,6. A comparação não é
de igual para igual, porque a resposta normal também mostra só dez; os demais servem a pedidos com limite maior e à `web_research`.

## Falta de um buscador

Reordenação das mesmas 24 respostas sem um deles (só o juiz A, que avaliou todos os documentos). Completo: 0,763; Exa isolado: 0,736.

| Sem… | Perplexity | SearXNG | Keenable | Exa | Parallel |
| --- | --- | --- | --- | --- | --- |
| nDCG@10 | 0,766 | 0,757 | 0,746 | 0,742 | 0,739 |

Nenhuma ausência derruba o resultado. No conjunto de ajuste, em que a queda foi simulada no motor completo, só com o SearXNG o nDCG foi a 0,45.
Com o SearXNG parado de verdade e o Parallel em limite, a busca respondeu em 2,0 s, com uma segunda rodada.

## Cota

Cerca de 7 chamadas por pergunta: uma a cada índice geral e o resto em buscas de fontes oficiais, reformulações e índices do tema. O Exa é o único com
crédito mensal em dinheiro: US$ 10, ou cerca de 1.400 buscas. O Parallel tem limite por hora e foi o que mais faltou durante os testes.
O cache de 30 minutos evita repetir chamadas.

## Conjunto de ajuste

Dez consultas, 702 documentos. Serviu para decidir o desenho; por isso, não prova superioridade. nDCG@10: rodízio 0,766, Exa 0,780, híbrido 0,76.

- A primeira versão, ordenada por um reclassificador local, fazia 0,605. O problema era a ordem, não os candidatos.
- Reclassificadores sozinhos: mMiniLM 0,56; bge-m3 0,54; gte 0,555; Qwen3-Reranker 0,576; Qwen3.5-4B em GPU 0,645. Nenhum melhorou a fusão por posição.
- Variar os pesos da fusão muda o nDCG em no máximo 0,02.

## Uso real pelo Hermes

Seis perguntas feitas ao agente (Copom, STJ e Pix, creatina, direitos autorais e IA, aposentadoria e dedução de educação no IR) voltaram com fontes
primárias. A leitura de páginas funcionou com Planalto, STF, PDF do STJ, PubMed, NEJM, SQLite, Stack Overflow e Jusbrasil.

## Limitações

- O sistema não demonstrou ordenar melhor que um rodízio, e a parte jurídica é a que mais tem a melhorar.
- 24 consultas detectam diferenças grandes, não pequenas. Os juízes não são especialistas humanos.
- Na consulta t17 o Keenable demorou e foi cortado; a coleta repetiu a busca para medir todos os buscadores. Em uso normal ele teria ficado de fora.
- Latência medida com o Hermes ocioso e um pedido por vez. A de t17, com cache, foi excluída.
- As camadas gratuitas podem mudar de limite ou acabar sem aviso.
- TinyFish, Tavily e Brave não foram testados ao vivo.
- O agente não escolheu a `web_research` por conta própria nos testes; é preciso pedi-la.

## Repetir

Os dados e as notas estão em `~/.local/share/hermes-metasearch/bench` (não vão para o repositório, por conterem trechos de terceiros). Dentro do Python do Hermes:

```bash
python bench/collect_test.py saida.json      # coleta
python bench/pool.py saida.json juizes 3     # folhas cegas
python bench/report.py saida.json juizes     # comparação
```
