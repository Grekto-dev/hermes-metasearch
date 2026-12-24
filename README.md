# Hermes Metasearch

Metapesquisa híbrida para o [Hermes Agent](https://github.com/NousResearch/hermes-agent). Fica atrás das ferramentas nativas
`web_search` e `web_extract`: o agente pesquisa como sempre, e cada busca consulta vários índices ao mesmo tempo, funde e
deduplica as respostas e pesquisa de novo quando a primeira rodada é insuficiente. Usa só camadas gratuitas.

```
pergunta ─► plano ─► índices em paralelo ─► fusão ─► deduplicação ─► diversidade ─► lacunas? ─► resposta
           idioma,   Exa, Parallel,         posição   URL, DOI,       por site e       │ sim
           tema,     Perplexity, Keenable,  ponderada texto, sentido  por história     └─► nova rodada
           camada    SearXNG, acadêmicos
```

- [Arquitetura e decisões](docs/ARQUITETURA.md)
- [Provedores, cotas e chaves](docs/PROVEDORES.md)
- [Testes e resultados](docs/RESULTADOS.md)

## Uso

Nada muda para quem usa o Hermes. Além das ferramentas nativas há a `web_research`, que faz várias buscas de uma vez, abre as
melhores páginas e devolve os trechos que respondem, com fontes e o que ficou sem cobertura. O Hermes a mantém no catálogo de
ferramentas sob demanda; para forçá-la, peça "use web_research".

```bash
hermes metasearch status                       # provedores, pausas, uso do dia e do mês
hermes metasearch search "pergunta" --limit 10 # pesquisa pelo terminal (--depth quick|standard|deep, --json)
hermes metasearch reset                        # limpa pausas e cache
hermes metasearch setup                        # instala ou repara os serviços locais
```

## Instalação

Linux ou Windows, com o [Hermes Agent](https://github.com/NousResearch/hermes-agent) já instalado. Não pede administrador, git nem chave.

```bash
hermes plugins install Grekto-dev/hermes-metasearch --enable
```

```bash
hermes metasearch setup
```

O `setup` instala dois serviços locais, ativa a metapesquisa como busca do Hermes e confere se tudo responde. A primeira vez baixa cerca de
400 MB e ocupa 700 MB. Rodar de novo repara o que faltar. Se o gateway estiver aberto, reinicie-o depois: `hermes gateway restart`.

- **Sem os serviços locais:** `hermes metasearch setup --light`. A busca nos índices remotos funciona igual. Perde-se o SearXNG, a deduplicação por
  sentido e a leitura de páginas nesta máquina, que passa a depender de leitores remotos com cota.
- **Mais resultados sem custo:** entre no Nous com `hermes portal` para somar o Perplexity (o comando também oferece trocar
  o modelo do Hermes; mantenha o seu, se preferir) e grave as [chaves gratuitas](docs/PROVEDORES.md) que quiser. A do
  Exa é a mais útil. Chaves e login são de cada computador: não vêm com o plugin.
- **Vários perfis do Hermes:** rode o `setup` em cada um. Os serviços são compartilhados.

| | Linux | Windows |
| --- | --- | --- |
| Pasta | `~/.local/share/hermes-metasearch` | `%LOCALAPPDATA%\hermes-metasearch` |
| Início automático | systemd do usuário | chave `Run` do usuário, a cada login |

Os serviços atendem só em 127.0.0.1, nas portas 8888 (SearXNG) e 8899 (auxiliar), ou em outras se elas já tiverem dono. No Linux sem systemd (contêiner,
alguns WSL) eles iniciam, mas não voltam sozinhos após reiniciar: rode o `setup` de novo. Em servidor sem login, `loginctl enable-linger` os mantém no ar.

### Atualizar

```bash
hermes plugins update metasearch
```

```bash
hermes metasearch setup
```

### Remover

```bash
hermes metasearch setup --remove --purge
```

```bash
hermes plugins remove metasearch
```

O primeiro para os serviços, devolve a busca que você usava antes e, com `--purge`, apaga modelos e ambientes. Faça nesta ordem.

## Configuração

Em `config.yaml`, sob `plugins.entries.metasearch.settings`, ou no formulário do plugin no Hermes Desktop.

| Chave | Padrão | Efeito |
| --- | --- | --- |
| `depth` | `auto` | `quick`, `standard` ou `deep` fixa a camada para toda busca |
| `disabled_providers` | `[]` | nomes como em `hermes metasearch status` |
| `searxng_url` | `http://127.0.0.1:8888` | vazio desativa o SearXNG |
| `helper_url` | `http://127.0.0.1:8899` | vazio dispensa o auxiliar local |
| `cache_minutes` | `30` | reaproveita respostas e poupa cota |

As chaves de API são opcionais e vão no `.env` do Hermes. Ver [PROVEDORES](docs/PROVEDORES.md).

## Testes

```bash
uv venv /tmp/ms && uv pip install --python /tmp/ms/bin/python pytest httpx pydantic
/tmp/ms/bin/python -m pytest --import-mode=importlib --rootdir=tests tests
/tmp/ms/bin/python tests/smoke_local.py    # instala, usa e remove os serviços numa pasta temporária
hermes plugins validate .
```
