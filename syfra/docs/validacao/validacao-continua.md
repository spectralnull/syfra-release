# Validação contínua do Syfra

[Documentação](../README.md#validação) · Validação

[Ambiente](#confirmar-a-origem-do-quantinsight-lite) · [Comandos](#comandos-de-desenvolvimento) · [Documentação](#verificar-a-documentação) · [Planejamento](#antes-de-publicar) · [Sem diff](#pesquisa-e-operação-sem-diff) · [Extensão](#mapa-e-extensão) · [Modelo de entrega](#modelo-de-entrega)

O comando roda no checkout de desenvolvimento em Linux, com Python 3.11+ e, para os testes de interface, as dependências já instaladas do projeto. O planejador usa a biblioteca padrão. Nenhuma rotina de validação é importada pelo caminho de sinais.

Para a fase 2, consulte [Inventário e validação histórica](validacao-historica.md) para identificar o motor e os limites dos dados.
Para a fase 3, consulte [Inteligência de seleção](inteligencia-selecao.md) com os contratos nativos, o experimento histórico e as instruções de reprodução.
Para a fase 3.5, consulte [Descoberta entre famílias](descoberta-familias.md) para avaliar geração, custos, seleção e generalização na janela Evidências.
Para a fase 4, consulte [Qualidade das oportunidades](qualidade-oportunidades.md) para separar sinal, trajetória, execução, exposição e redundância.

## Comandos de desenvolvimento

Após [instalar o Syfra](../operacao/terminal.md#instalar-e-abrir-o-syfra), [confirme a origem do QuantInsight Lite](#confirmar-a-origem-do-quantinsight-lite). Execute os comandos na raiz do projeto e selecione os testes conforme o [plano de impacto](#antes-de-publicar).

| Comando | O que verifica |
| --- | --- |
| `python3 -B -m unittest validation.tests.test_documentation` | Links locais, títulos de destino e cobertura do índice. |
| `npm run typecheck` | Tipos da interface. |
| `npx --no-install vitest run --pool=threads --dir src` | Interface, domínio e persistência do cliente. |
| `python3 -B -m unittest discover -s bin/tests` | Inicialização do painel e abertura do navegador com processos simulados. |
| `python3 -B -m unittest diagnostics.test_collect diagnostics.test_retention` | Coleta, busca e rotação dos logs em bancos de teste. |
| `npm run build` e `npm run preview` | Geração da aplicação estática em `dist/` e visualização local do último build. |

## Verificar a documentação

Na raiz do Syfra, com o [ambiente do Lite](#confirmar-a-origem-do-quantinsight-lite) configurado, execute o teste offline e confira o plano.

```sh
python3 -B -m unittest -v validation.tests.test_documentation
npm run validate -- plan --base HEAD
```

O verificador `documentation` confere o [índice](../README.md), os arquivos públicos de `docs/`, `README.md` e `AGENTS.md`. Ele verifica destinos locais de links e imagens em linha, âncoras de títulos Markdown iniciados por `#` e classificação no [registro](../../validation/registry.json). Ignora blocos de código e URLs externas. Confira caminhos em comandos e imports separadamente. Em caso de falha, o teste indica página, linha e destino ou lista os arquivos que faltam no índice.

O [texto Paper misto](../exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt) entra no [editor](../../src/research/ResearchEditor.tsx), no teste Python e na cópia isolada do verificador `destination`. Os [perfis Sweep](../README.md#exemplos) e os guias da estratégia e da auditoria fazem parte do [relatório Sweep](../../research/sweep_validation/publish.py). Os caminhos anteriores no registro permitem classificar remoções ao comparar revisões que atravessam a reorganização.

Depois de mover um anexo, compare o conteúdo com a versão de referência e confira o leitor ou exportador correspondente. Para reverter, restaure juntos documentos, consumidores e registro da mesma revisão. Preserve históricos e relatórios já emitidos.

## Antes de publicar

Respeite o [escopo do Syfra](../../AGENTS.md#escopo-padrão-exclusivo-do-syfra) ao selecionar os comandos aplicáveis.

Na raiz do Syfra, para comparar a árvore local com a referência, incluindo alterações preparadas e arquivos novos visíveis ao Git, execute

```sh
npm run validate -- plan --base HEAD
npm test
npm run typecheck
npm run validate:matrix
python3 -B -m validation run --base HEAD
```

Substitua `HEAD` pelo commit de referência quando a candidata já tiver commits. O plano explica `run`, `reuse`, `skip` e `pending`. Só `run` executa o plano e grava evidências. A saída JSON de `plan` contém os arquivos e hashes, as dependências, os motivos, os requisitos e os orçamentos. A saída JSON de `run` inclui o plano. Para consumir JSON diretamente, use `python3 -B -m validation` ou `npm run --silent validate --`.

A distribuição nativa para macOS tem [instruções e testes no syfra-mac](https://github.com/spectralnull/syfra-release/tree/main/syfra-mac). O procedimento abaixo verifica exclusivamente o kit histórico que executa Linux em uma máquina virtual.

Para verificar esse kit, prepare um **novo** ZIP local em diretório temporário. O empacotador usa os projetos irmãos e o wheel fixado em `packaging/macos/build_zip.py`. Ele lê os arquivos rastreados e as adições explícitas da lista de distribuição. Registre no Git os novos arquivos públicos que precisam entrar no kit. A comparação identifica ausências no pacote.

```sh
mkdir -p .state/validation
kit=$(mktemp -d .state/validation/kit.XXXXXXXX)
python3 -B packaging/macos/build_zip.py --output "$kit/candidate.zip"
python3 -B -m validation run --base HEAD --archive "$kit/candidate.zip"
```

O build compara os bytes gravados com os insumos antes da substituição atômica. O verificador `distribution` reconstrói o manifesto esperado com as fontes atuais, compara inclusive worker, QuantInsight, wheel e instalador, sem extrair ou executar o kit. `--archive` sozinho verifica o ZIP. Um manifesto válido pode pertencer a um runtime antigo. O ZIP anterior e o estado instalado ficam intactos. Testes e o CLI de desenvolvimento não integram o runtime financeiro do pacote.

A saída de `run` é 1 em falha de verificação, 2 em falta de classificação ou validação técnica, quantitativa ou de protocolo, e 0 quando essas verificações aplicáveis terminaram. Uma medição inconclusiva ainda é uma medição. Ausência de observação operacional aparece em separado. Sem mudança efetiva o resultado pode ser não aplicável. Nenhum código de saída é autorização de operação.

## Pesquisa e operação sem diff

```sh
python3 -B -m validation plan --change validation/examples/profile.json
python3 -B -m validation run --change validation/examples/selection.json --fresh
python3 -B -m validation history --component ranking
python3 -B -m validation registry
```

Para detectar uma troca de motor ou de fontes dos projetos irmãos, execute `python3 -B -m validation plan --reference-report ID`. O inventário anterior é comparado aos módulos atuais mesmo sem diff no Syfra. As fontes são conferidas novamente antes de gravar resultados.

Use `history --report ID` para exportar um relatório e `--fresh` para repetir sem cache. Compare `resultHash` no mesmo ambiente. O ID externo inclui hora e origem de reuso. O hash de reprodução exclui ambos. Os resultados permanecem em `.state/validation/v1/<ID>.json`, com publicação por conteúdo, sem sobrescrever versões. Guarde junto o JSON de entrada sanitizado e as revisões de código referidas. O armazenamento é local, sem assinatura ou serviço de retenção.

O [esquema v1](../../validation/schema.json) publica `change`, `component`, `check`, `registry`, `plan` e `report`. Cada revisão associa IDs estáveis a insumos efetivos. Use `kind: snapshot` para exportações sanitizadas. Copie a saída resolvida do compilador em `compiled`, identidades/versionamento em `model`, `data`, `policy`, `version`, `destination` e referências pseudônimas de conta e campanha em `scope`. Registre a definição efetiva ou seu hash ao importar. Os campos opcionais `interpreted`, `evaluated` e `published` representam a mesma projeção normalizada. Qualquer divergência dessas etapas em relação ao compilado é uma falha. `request` é texto sanitizado opcional. Só seu hash aparece no relatório. Texto isolado não altera a identidade econômica.

Para combinar declaração e código, use `--base REV --change arquivo.json`. Um exemplo de declaração é `{"schema":1,"kind":"development","base":{},"candidate":{},"declared":{"console":["destination"]}}`. As declarações acrescentam efeitos. Uma mudança de efeito em `candidate.ID.effects` também entra no plano. Uma revisão de código sem par de decisões disponível fica pendente nos adaptadores que exigem esse par. O executor não roda código da revisão antiga.

Forneça somente documentos públicos de validação. O inventário omite arquivos privados, inclusive `configs.md`, `execution/accounts.json`, bancos e ambientes. Para alterações confidenciais, exporte separadamente a identidade efetiva sem credenciais. Não use arquivos de produção como entrada. Os verificadores recebem um ambiente reduzido, diretório temporário e limites de CPU, memória, tamanho por arquivo e tempo. O processo Python bloqueia rede e restringe subprocessos e escrita. O Vitest recebe uma cópia do código de interface, sem servidor ou configuração do terminal. Os adaptadores e testes são código revisado local, sem isolamento para executar código hostil.

## Confirmar a origem do QuantInsight Lite

O padrão do Syfra e da integração com o AlgoMaker é o checkout irmão `quantinsight-lite`. O módulo Python conserva o nome `quantinsight`. Confira sua origem antes de comparar resultados com o mesmo worker, dependências e relatório de referência. Execute os comandos na raiz do Syfra.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
python3 -B -c 'from importlib.util import find_spec; import os, pathlib; assert pathlib.Path(find_spec("quantinsight").origin).resolve().is_relative_to(pathlib.Path(os.environ["QUANTINSIGHT_ROOT"]) / "src/quantinsight")'
python3 -B -m validation plan --reference-report ID
python3 -B -m validation run --reference-report ID --fresh
npm run validate:matrix
```

O registro inclui a origem Python, o projeto, os scripts de exemplo OCC e de histórico Bybit e as entradas públicas dos testes. O verificador `quantinsight-runtime` resolve os imports dos consumidores e testa sinais, dados e preços com o motor local. O guia do Lite (`../quantinsight-lite/README.md`) mostra como comparar os resultados das duas edições em processos distintos. O nome e a versão da distribuição são iguais por contrato com o Windows. Confira a revisão e o hash das fontes, inclusive ao gerar e verificar os ZIPs com o mesmo `QUANTINSIGHT_ROOT`. No kit macOS, `--quantinsight` explícito tem precedência.

Ao terminar o ensaio, restaure a variável anterior ou encerre a sessão. Uma nova origem pode mudar a proveniência do modelo. Preserve as revisões de campanha, os históricos, as ordens e as proteções até a reconciliação do operador.

## Demonstração reproduzível

```sh
mkdir -p .state/validation
python3 -B -m validation.demo > .state/validation/demonstracao.md
npm run --silent validate:matrix > .state/validation/aceite.md
```

A demonstração usa os [pares versionados](../../validation/examples). Cada link abre o relatório JSON com o evento, insumos, hashes e testes. É possível rodar cada exemplo isoladamente com `--change`.

A [matriz de aceite](../../validation/matrix.py) lista os cenários em `CASES`. O planejador decide os testes por capacidade sem consultar essa lista. Cada cenário verifica o plano individual e exige os testes Python ou arquivos Vitest aprovados na execução conjunta sem cache. Falha, teste ausente, escopo incorreto ou dependência indisponível impedem o aceite do contrato correspondente. O índice em `v1/matrices/` relaciona os resultados e os testes exigidos por área responsável. A simulação não comprova a operação de uma instalação. O relatório conjunto deixa pendentes os pares, o ZIP e as observações que não recebeu. Use os experimentos e o comando de entrega para avaliar esses insumos.

No terminal, abra **Evidências** nas ações da campanha em **Research** ou na janela **Strategy** de **System**. Escolha o JSON do relatório em `.state/validation/v1/` ou o exportado por `history --report ID`. Filtre o componente, abra as revisões e examine a primeira divergência, entradas, custos, testes e alertas. A leitura acontece no navegador, sem envio do arquivo ao servidor. O leitor confere a estrutura e exige `authorization: none`. A origem do arquivo é declarada pelo autor. Consulte o histórico local para conferir o hash e a procedência. Um relatório sintético continua sintético mesmo com uma conta selecionada. O teste `npm run test:system-browser` usa o bundle em `dist/`, Playwright e Chrome com respostas HTTP simuladas.

| Entrada | Verificação e limite |
|---|---|
| `profile.json` | Usa o manifesto e a normalização do worker e o contrato do Syfra. Na fronteira de PF 1,3 a aprovação muda ao subir o limite exclusivo de 1,2 para 1,3. A contabilidade parte de resultados líquidos sintéticos. |
| `selection.json` | Compara o desempate por ID de `execution.engine.eligible` com menor duração e depois ID no mesmo PF exato. O candidato existe só na simulação. Mesmas alternativas, horários e livros por par. O primeiro recibo leva às taxas, funding, profundidade, saída e resultado líquido de ambos os lados. |
| `visual.json` | Exercita os modos do canvas real, foco, atalhos declarados, geometria desenhada, cores e restauração de janelas. Sem mercado. O teste no Chrome do leitor em System é independente. |
| `unknown.json` | Lacuna deliberada. `plan` e `run` devolvem 2 até haver classificação. |
| `native.json` | Mostra uma lacuna intencional na cobertura do Databank. Os testes de contrato passam, a comparação fica pendente e `run` devolve 2. |
| `clock.json` | Fluxo interno de contagens, com relógios de evento e disponibilidade, precisão e revisão. Compara cortes e separa divergência de execução de atraso da fonte. A demonstração muda apenas o corte e imprime quais verificações continuam reutilizáveis. |
| `filter.json` | Escolhe limites em quatro eventos anteriores à confirmação. Registra tentativas e duplicatas com orçamento igual. Conserva as 12 oportunidades posteriores, inclusive rejeitadas e inelegíveis. Mede o efeito em pontos, controle aleatório de mesma frequência e custo dobrado. |
| `health.json` | Atribui o alerta à redução de frequência em duas revisões seguidas. Separa o intervalo com dados indisponíveis. |

O executor registra o hash do protocolo antes da medição em `protocols/`. No desempate, uma tentativa pré-especificada usa 12 oportunidades cronológicas fora do corte de inscrição e uma vaga por vez. O seletor só vê recibos. Cada oportunidade começa sem posição e com capital reiniciado. O intervalo percentil usa 2.000 reamostragens dos blocos de diferenças pareadas. Seis blocos sintéticos demonstram a mecânica. O relatório expõe a hipótese de independência, concentração, pior resultado, estabilidade por bloco e sensibilidade à taxa dobrada com fills fixos. O protocolo deste exemplo devolve insuficiência em cobertura incompleta, blocos insuficientes, concentração de metade do efeito absoluto ou busca múltipla sem ajuste. Estes critérios pertencem ao adaptador. Dados sintéticos não estabelecem rentabilidade futura.

Em `filter.json`, os dois lados devem apresentar o mesmo painel cronológico, modelo, política e destino. O ajuste declarado termina antes de `fitEnd`. A escolha considera apenas resultados encerrados antes de `cut`. A confirmação termina antes de `end`. Eventos sobrepostos, faltantes, conhecidos tarde ou com liquidação atravessando um corte impedem a conclusão. Marque `explored` quando uma decisão tiver usado a confirmação. Uma janela explorada produz evidência insuficiente. O painel e o histórico de ajustes são fornecidos pelo autor. O registro local sozinho não prova que ele nunca viu o período final.

## Mapa e extensão

O [registro](../../validation/registry.json) usa a primeira regra de caminho correspondente. Importações Python e TypeScript relativas observadas complementam contratos declarados. A busca por consumidores fecha ciclos sem recursão infinita. Contratos incompatíveis, caminhos sem classificação e módulos novos sob diretórios de domínio cobertos apenas por glob exigem revisão. Omitir uma capacidade não elimina efeitos já declarados. Evidências dependem das duas identidades efetivas, das fontes relevantes, do verificador e de sua versão, requisitos e prazo. Uma reutilização não renova o prazo.

| Caminho | Relação coberta |
|---|---|
| `src/research`, `src/strategies/control`, `research/service.py` | Intenção, confirmação e escopo → manifesto, perfil preparado e recibo → campanha e política. |
| `research/databank_factory.py` | Backtest por ID via `run_backtest_rpc`. O adaptador usa `_summary` com relatório fornecido. Cobertura, período, precisão e genoma opaco têm verificação própria. |
| `../zustmme/research_profile.py`, `factory/prepare_research.py`, `factory/campaign.py` | Contratos e modelo → regras, inclusive AlgoMaker quando suportado → ledger e replay Paper do worker. `screen` chama somente `campaign_screen` e QuantInsight no Python do motor. Usa os caminhos de `research/sweep_validation/run.sh`, inclusive `QI_EXTRA_PACKAGES`. |
| `execution/signal_outbox.py`, `engine.py`, `replay.py` | Disponibilidade → seleção → reserva, fills e reconciliação. Ordens manuais usam testes de tickets com venue simulada. |
| `src/flow`, `src/strategies`, `src/system`, `diagnostics` | Renderização, risco mostrado, resultados reconciliados e retenção. Dados operacionais entram via projeções sanitizadas fornecidas pelo operador. |
| `bin/syfra`, `packaging/macos`, patches em `research/runtime` e `execution/runtime` | Launcher com processos simulados, política de distribuição e identidade dos módulos efetivamente empacotados. |

A presença dos módulos de backtest, walk-forward, robustez e Monte Carlo é inventariada sem carregar o motor, consultar licença ou ampliar MCP. O inventário separa presença, vínculo e disponibilidade confirmada. O acesso efetivo às funções externas permanece não confirmado. Ausência do worker, de QuantInsight ou de dependências do motor não impede as verificações puramente internas.

Para adicionar uma capacidade, registre o componente com `paths`, contrato de saída versionado em `provides`, entradas em `consumes`, capacidades e efeitos. Para um arquivo novo do domínio use caminho explícito. Se houver verificador adequado, reaproveite sua capacidade. Para efeito novo, declare um `Check` com versão, seletores, requisitos, custo em segundos, saídas, eixo, dependências adicionais e validade. Registre uma função confiável com `@register` e importe o módulo em `checks.py`. Consulte [o contrato de tempo](../../validation/timing.py) e [a extensão fictícia](../../validation/tests/test_core.py). Só os adaptadores interpretam dados de mercado. Acrescente testes de sucesso, fronteira, falha e invalidação. Atualize o contrato e a versão ao mudar a semântica.

## Preservação, lacunas e reversão

A cada revisão, forneça intervalos ordenados em `observations` como em [health.json](../../validation/examples/health.json). Para um componente por vez, informe a versão e a política `review` com área responsável, cadência, mínimo de intervalos, persistência, frequência mínima, latência máxima e tolerância. Use a mesma unidade temporal nos horários, cadência e latência. Cada amostra identifica componente e versão. Só a demonstração sintética aceita o formato simplificado de `clock.json`. O diagnóstico distingue falha da auditoria, serviço, atraso, qualidade de dados, distribuição, frequência, decisões, execução e resultado. Intervalos sem oportunidades não indicam indisponibilidade. Falhas de auditoria, serviço e cadência geram alerta imediato. As demais camadas exigem ocorrências consecutivas no lote fornecido. A próxima revisão é uma indicação no relatório. Sem observações, o estado operacional permanece desconhecido.

Permanecem pendentes captura automática do console e do journal, classificação semântica de imports dinâmicos, comparação geral de revisões arbitrárias, busca aninhada e confirmação independente, estimativa de dependência real, execução em sombra, alertas entre lotes e testes de instalação e reversão em uma VM macOS limpa. Não há promoção automática. Investigue a primeira camada divergente, recalcule a evidência vencida e compare novamente sob o mesmo protocolo. Para recuar, volte à referência de código revisada e mantenha relatórios e contratos anteriores. Preserve o worker responsável pelas posições abertas, proteções, estado e ordens. Não aplique o ZIP, reinicie serviços ou troque campanhas como parte da auditoria.

## Modelo de entrega

- Qual revisão mudou, quais entradas e consumidores foram afetados e o que ficou fora do escopo?
- Quais testes e limites foram usados? O que passou, falhou ou continua pendente?
- Qual ID de evidência e comando reproduzem a primeira divergência?
- Qual o efeito econômico líquido, a incerteza e as limitações, ou por que não se aplica?
- Como observar a versão integrada e reverter preservando posições?
