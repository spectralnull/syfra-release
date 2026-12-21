# Fase 2 · inventário e validação histórica

[Documentação](../README.md#validação) · Validação

## Inventário anterior à comparação

Em 13/12/2026, `python3 -B -m validation.motor --status` encontrou o motor 0.0.219 selecionado por `research.databank.motor_python`. As sete APIs foram importadas no Python do motor. O catálogo respondeu e os manipuladores abaixo estão registrados. O painel local e a verificação nativa confirmaram a licença ativa. A mineração estava permitida. Nenhum dos sete métodos principais estava na lista de métodos exclusivamente premium e a verificação de permissão dos sete foi positiva.

| Módulo | Interface disponível | Compatibilidade e lacuna |
|---|---|---|
| Backtest | `backtest.run` | Syfra já usa `run_backtest_rpc` por ID no Databank. Conferir período, custos, precisão e cobertura do recibo. Um ID válido pode ocultar a definição. |
| Generator | `generator.preflight`, `generator.run`, `generator.status` | Candidato a descoberta. Falta mapear o vocabulário, universo e orçamentos do Factory. O histórico atual registra candidatas de uma grade local. |
| Optimizer | `optimizer.run` | Candidato a ajuste dentro da formação. Exige parâmetros nativos, histórico de tentativas e corte sem sobreposição. |
| Robustness | `robustness.run`, `robustness.deflacao` | Candidato a perturbações e correção de busca. Falta comprovar equivalência de objetivos e contabilizar as buscas anteriores. |
| Walkforward | `walkforward.run`, `walkforward.matrix` | Candidato a reotimização temporal. Validar primeiro cortes, aquecimento, purga de posições e disponibilidade de dados. |
| Monte Carlo | `montecarlo.run`, `mc_from_daily_blocks` | A função de blocos recebe PnLs diários, capital, bloco, número de simulações e gerador aleatório. A comparação de seleção exige o universo completo e a elegibilidade de cada alternativa. |
| Portfolio | `portfolio.run`, `portfolio.split`, `portfolio.montecarlo`, `portfolio.estrutura`, `portfolio.dimensionar` | Candidato a análise conjunta após reconciliar prioridades, capital compartilhado, marcação e conflitos do Monitor. |

Em 14/12/2026, a consulta adicional ao motor 0.0.219 confirmou que `mm_engine.robustness.api.whatif_run_rpc` está registrado como `whatif.run` e permitido pela licença local. Ele exige uma estratégia salva e refaz a simulação. A [comparação com o livro do Factory](../referencia/whatif.md) registra os limites de compatibilidade.

O inventário consulta assinaturas, registros e o status oficial em processo separado, limita recursos, bloqueia rede e não executa os trabalhos. A permissão do método não garante compatibilidade de cada pedido, instrumento ou perfil. Não ativa ou exporta licenças. Sem `--status`, usa um diretório pessoal descartável e deixa a licença indeterminada. A sessão de pesquisa do MCP continua limitada a `capacidades`, `chip` e `destinos_listar`. Nenhum método quantitativo foi exposto por ela. Inventários por hash ficam em `.state/validation/v1/motors/`.

## Lacunas dos dados

O recorte `.state/validacao-v6/` tem mercados públicos históricos, eventos, resultados de formação, listas congeladas, relatórios posteriores e carteiras simuladas do Monitor. As tabelas posteriores originais contêm apenas aprovadas. Tratar a falta de execução independente das reprovadas como retorno zero distorceria os controles. O histórico de tentativas anteriores à grade é incompleto. Os catálogos contemporâneos não cobrem os três cortes. A composição usada é retrospectiva e pode conter viés de sobrevivência. O horário de disponibilidade de cada cotação e as filas da corretora não foram observados. As séries são reais, as execuções são simuladas.

O [protocolo](../../validation/examples/historical.json) define de antemão o contraste desta reprodução. A hipótese principal é se o filtro de aprovação do Factory seleciona estratégias com maior variação líquida de equity na janela seguinte do que uma escolha uniforme com a mesma quantidade por janela e saída. A unidade é uma estratégia em um período posterior, iniciada sem posição. O denominador inclui estratégias sem operação. A curva inclui a última marca de posições abertas. O controle iguala quantidade e estratos, sem garantir giro ou risco realizados iguais.

As janelas já foram exploradas em [estudo anterior](sweep-v6-validacao.md). O protocolo atual não as transforma em confirmação inédita. Resultados de sensibilidade e do Monitor são descritivos. A confirmação exige novas janelas, cobertura de universo contemporâneo, orçamento completo da busca e outra revisão congelada. Acompanhamento prospectivo requer observações posteriores separadas, sem promoção automática.

## Executar e reproduzir

Use o checkout de desenvolvimento com o arquivo de pesquisa local já disponível. Nenhum comando abaixo executa a coleta original, o supervisor, o gerenciador de contas ou o Monitor.

```sh
mkdir -p .state/validation
python3 -B -m validation.motor --status > .state/validation/motor.json
python3 -B -m validation plan --change validation/examples/historical.json
python3 -B -m validation run --change validation/examples/historical.json --fresh --json > .state/validation/historico.json
python3 -B -m validation.historical_report --verify > .state/validation/historico.md
```

O último comando usa o relatório histórico mais recente. Para fixar uma execução, acrescente `--report ID`. A opção `--verify` verifica os arquivos por SHA-256 e recalcula os contrastes e controles a partir do painel salvo. Para reproduzir também as operações a partir dos preços, repita o comando `run`. Compare os hashes do painel e dos livros de operações. O `resultHash` inclui as versões dos verificadores e as fontes. Os relatórios v1 podem ser abertos em **Evidências** no Research ou no System.

O componente `factory-history` usa o planejador, o executor isolado, os protocolos e o histórico existentes. A preparação custa alguns minutos com uma thread e tem orçamento de 300 segundos de CPU. A análise econômica consome apenas uma execução quantitativa concluída no mesmo plano. A verificação expira imediatamente para exigir nova leitura na próxima execução. Uma falha de integridade bloqueia a medição. Fontes ausentes deixam pendência. A validação não dispara novos downloads.

O adaptador [sweep_archive](../../validation/sweep_archive.py) lê somente arquivos permitidos da exportação. Ele valida o manifesto fixado no par, os hashes das tabelas, as listas congeladas e os arquivos de mercado. Lê LAST, MARK e funding históricos, eventos já classificados, perfis compilados, aprovações e reprovações. As estratégias elegíveis passam pelo mesmo simulador do worker. A admissão ocorre após o fechamento da barra de sinal. Cada aprovada é reconciliada com o relatório original. Os recibos do Monitor são lidos dos arquivos da pesquisa, sem consultar o banco operacional. Horários Paper observados e preenchimentos modelados têm origens diferentes. A projeção prospectiva continua sem evidência.

A comparação mantém a seleção da formação separada dos resultados e exige uma observação posterior por candidata elegível. As 1.000 permutações compartilham a prioridade de cada contrato em todas as janelas e saídas. A referência principal usa a esperança exata do controle. A cauda empírica unilateral usa correção de uma observação e ajuste de Bonferroni para cinco contrastes declarados. A sensibilidade mede mínimos de operações sem reescolher o filtro. O contraste de PF classifica as aprovadas por razão exata e usa o ID apenas nos empates. O acompanhamento por janela mostra oscilações sem gerar decisões de troca. A amostra temporal não permite afirmar tendência, e o tamanho anterior da busca permanece desconhecido.

## Extensão e artefatos

O comparador [matched](../../validation/panels.py) aceita identidades, agrupamentos, estratos, regra de seleção, orçamento, sementes e resultados separados. O primeiro estrato indica a janela. Os registros de seleção só podem conter atributos disponíveis no corte. O produtor é responsável pela semântica do relógio, elegibilidade, unidade monetária e contabilidade. Para outras fontes, registre outra capacidade e o produtor correspondente. Implemente adaptadores de medidas diferentes quando não houver contabilidade financeira. Nenhum limite de PF, timeframe ou regra de saída foi imposto ao planejador.

O registro aceita `artifacts` para saídas JSONL compactadas produzidas em diretório temporário e `after` para verificações que consomem resultados anteriores no mesmo plano. Registre antes os pré-requisitos e use validade zero para os consumidores. O arquivo do relatório aponta para `v1/artifacts/<sha256>.jsonl.gz`.

| Arquivo lógico | Conteúdo |
|---|---|
| `panel` | Estratégia por período e contrato, atributos da formação, motivo da seleção, indisponibilidade, resultado posterior e hash do mercado. |
| `operations` | Operações e posições marcadas, com recibos do replay, relógios, taxas e funding. |
| `monitor` | Oportunidades aceitas e recusadas, operações simuladas, carteiras e períodos. Os braços `matched` e `observed` representam o subconjunto de recibos pareados. |

A análise histórica é retrospectiva. Permanecem abertos a descoberta geral em motores diferentes, os testes aninhados em amostra inédita, o ajuste por todas as tentativas de mineração e o acompanhamento prospectivo contínuo. Preserve os exportadores originais e o histórico para reverter a mudança de código sem alterar posições, configurações ou proteções.

Para este estudo, a equipe de pesquisa pode revisar cada nova janela completa de 30 dias contra a referência uniforme congelada. Confira cobertura e relógios antes de avaliar o efeito, a concentração absoluta por contrato, os custos e a utilização das vagas. Investigue deterioração por camada, começando por fontes e decisões. Reabra a hipótese em descoberta se mudar os critérios. Preserve a janela seguinte para confirmação e mantenha a operação sob a política autorizada.

Ao terminar uma comparação isolada com `--change`, o CLI relê a entrada, recompõe o plano e confere os componentes atingidos, as fontes dos verificadores e suas dependências transitivas. Uma edição simultânea na interface que não participa do cálculo não invalida os livros. O inventário global registrado é o do início da execução. A verificação de entrega com revisão Git, instalação de referência ou ZIP continua exigindo estabilidade de todas as fontes.
