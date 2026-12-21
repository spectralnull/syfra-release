# Sweep V6-A no Factory

[Documentação](../README.md#referência) · Referência

[Paper](#como-pesquisar-em-paper) · [BingX](#como-pesquisar-com-destino-live-bingx) · [Dimensionamento](#capital-por-teste-e-margem-do-monitor) · [Auditoria](../validacao/sweep-v6-validacao.md) · [Verificação offline](#verificação-local-sem-ordens)

## Como pesquisar em Paper

Na carteira Paper, abra `/pesquisa`, selecione **Sweep V6-A · 15m** e revise as saídas e o piso no recibo. O Factory processa um fluxo de entrada por contrato e um livro por saída solicitada. A exportação contém as estratégias aprovadas e as métricas da campanha selecionada.

```text
/pesquisa Use Sweep V6-A em Bybit LAST 15m para todos os perpétuos cripto USDT.
Teste T8, T16 e 3R com stop no pavio original. Sem piso de trades.
Use 30 dias completos fora da amostra, 1.000 USDT iniciais, 250 USDT por entrada,
PF líquido > 1,20 e drawdown máximo ≤ 20%. Use 3 núcleos e prazo de entrada de 30 segundos.
Use a carteira Paper selecionada, entrada e saída a mercado. Observe a V6-B.
```

O [perfil Paper](../exemplos/sweep-v6-paper.json) compila sem iniciar serviços com
`../zustmme/ops/start-worker.sh prepare-research < docs/exemplos/sweep-v6-paper.json`.
O destino Paper exige carteira, com política de ordens explícita. O replay da regressão herda os valores do arquivo histórico e usa os simuladores originais de nominal fixo.

| Parâmetro V6 | Valores |
|---|---|
| `preset` | `zustmme.bybit.pivot_sweep.v6` |
| `sweepExits` | `all` por padrão, `timed`, `T8`, `T16` ou `3R`. A opção 3R corresponde a `sweep_wick_3r` e usa a proteção Paper `sweep_wick_rr` fixa em 3R. |
| `minClosedTrades` | Opcional. Para aplicá-lo, peça por exemplo “mínimo de 10 trades encerrados OOS”. Uma contagem igual ao piso satisfaz este critério. |
| `observeV6B` | Desligada por padrão. Quando ligada, registra extremos concorrentes e a faixa abaixo de 0,75 ATR. |

O serviço exige sinais puros da V6-A. O Monitor revalida o modelo, o piso, os critérios financeiros e a política da carteira. O contrato continua sujeito ao limite de posições mesmo quando várias saídas recebem aprovação.

## Como pesquisar com destino Live BingX

Em `/pesquisa`, selecione a conta BingX e o exemplo **Sweep V6-A · BingX · 15m**. A origem continua sendo Bybit Linear LAST. Apenas a V6-A aprovada, dentro da janela e com contrato equivalente na BingX, pode passar pela admissão. A V6-B é diagnóstica. O recibo de uma nova pesquisa vincula a conta, o ambiente, a campanha e a política. Cada execução live requer autorização explícita.

Use `timed` para T8 e T16 juntos ou selecione um dos dois. Para stop no pavio e alvo 3R crie uma pesquisa separada com `sweepExits=3R` e `exitMode=sweep_wick_3r`. Uma autorização tem uma única política de saída. A opção `all` segue disponível para testar as três saídas em Paper. Os valores do exemplo são editáveis. O nominal do backtest é independente da margem por posição do Monitor.

### Capital por teste e margem do Monitor

Para pesquisar com reinvestimento, substitua a frase sobre capital e nominal do exemplo por este trecho. Mantenha as regras de sinal, saída, custos e aprovação do pedido.

> Comece cada backtest com 100 USDT. Use 100% do patrimônio disponível a cada nova entrada (backtestSizing=available_equity).
>
> No Monitor, divida a margem dedicada em 5 parcelas iguais e use até 5 posições simultâneas. Use a alavancagem vigente por contrato e lado (useVenueLeverage=true), respeitando o teto autorizado da conta.

O manifesto anuncia `positionSizingVersion=1`. O perfil de pesquisa guarda `backtestSizing` e omite `fixedQuoteUsdt`. O AlgoMaker compila `all_in`. Cada contrato e saída começa com saldo próprio. O nominal a 1× antes do ajuste ao lote é o saldo realizado dividido por `1 + taxa de entrada`. O preço de execução inclui o deslizamento do modelo. A realização, as taxas de saída e o funding afetam o saldo da entrada seguinte. Se o saldo ficar abaixo do mínimo negociável, a entrada fica sem execução. O modo de nominal fixo e os recibos anteriores continuam disponíveis.

O recibo live vincula a conta, o ambiente, a margem por vaga, a alavancagem e o prazo de entrada. A divisão usa a margem do Monitor revisada para autorização. Com 100 USDT dedicados e cinco vagas, cada vaga admite até 20 USDT, incluindo reservas. O limite continua valendo após a primeira entrada. A divisão independe do capital inicial do backtest. O executor consulta a alavancagem por lado na BingX e por contrato no modo unidirecional da Bybit. Um valor ausente ou acima do teto bloqueia a entrada. O executor mantém a configuração da corretora. O teto publicado para os Sweeps é 10× e um teto menor pode ser vinculado ao pedido. Um valor exato conflita com a escolha de alavancagem vigente.

O interpretador reconhece “Não utilize nominal fixo por entrada” como exclusão do nominal fixo. Para dividir a margem em 27 vagas, use “Divida a margem dedicada ao Monitor em 27 parcelas iguais. Use no máximo uma parcela por posição e até 27 posições simultâneas.” A fração de 1/27 por posição e a quantidade de parcelas devem concordar com esse limite. No recibo, confira `maxPositions=27` e `positionSizing=margin_per_slot`, sem `marginPerSlotUsdt`. O divisor permanece 27 enquanto as vagas são ocupadas. Se um pedido anterior já exibe a pergunta sobre o dimensionamento, “margem por vaga” seleciona essa divisão e mantém o limite informado.

### Verificação de dimensionamento

Referências de código Syfra `085bcb1` e worker `5695f74`, AlgoMaker 0.0.219. O [patch do worker](../../research/runtime/sweep-sizing.patch) corresponde a essa base. Para conferir o código já aplicado, rode `git -C ../zustmme apply --reverse --check "$PWD/research/runtime/sweep-sizing.patch"`. A publicação requer controlador e Monitor com `position_sizing_protocol=1` e executor com `position_sizing_worker` no heartbeat da conta. Recarregue somente em janela operacional autorizada.

Para reproduzir sem corretora, use o Python local e o ambiente do motor com QuantInsight instalado. Os testes usam preços sintéticos, livro e conta simulados, relógio controlado e diretórios temporários.

```sh
python3 -B -m unittest research.tests.test_sweep_v6_pipeline research.tests.test_sizing_terms research.tests.test_targets execution.tests.test_research_activation
npm run validate -- plan --base HEAD
python3 -B -m validation run --base HEAD
```

No repositório do worker, com a raiz e `factory` no `PYTHONPATH` do motor, execute `python -B -m unittest discover -s factory -p test_sweep_sizing.py`. Com saldo inicial de 100 USDT, o controle de nominal fixo de 95 USDT deixa de entrar após a primeira perda. Com capitalização, os cinco sinais geram operações, com dois lotes sucessivamente menores e depois dois maiores. A prova cobre T8, T16, replay Paper e saída por pavio. O teste por campanha compara o mesmo conjunto de candles de 15 minutos no Factory e no Monitor. Esses resultados verificam a contabilidade. A vantagem econômica exige amostra independente e protocolo próprio.

Após a integração, confira os campos de dimensionamento no recibo e o primeiro lote após perda e ganho. Compare também o prazo, o teto por vaga, os motivos de recusa e o heartbeat da conta. Para reverter, mantenha disponível o executor compatível enquanto houver assinaturas, posições, ordens ou proteções dependentes. Restaure os artefatos anteriores em janela autorizada após a conciliação. Preserve os bancos, os recibos, as seleções e o histórico. Evite reprocessar sinais ou reescrever os perfis antigos.

### Ordens na BingX

- **Manual Trading** abre a revisão por contrato, lado e margem. **Positions → Fechar posição** permite escolher quantidade total ou parcial e envia uma redução `reduceOnly` após nova conferência da posição. Ordens concorrentes, proteção com gestão própria ou identidade incerta podem impedir a ação. Uma posição externa em outro contrato continua consumindo saldo.
- **Order Type** oferece Market para execução imediata ao preço disponível e Limit para o preço indicado ou melhor. Market fica sem preço limite e sem `timeInForce`. A margem exibida é estimada a partir do livro, das taxas e da alavancagem observada. O preço efetivo pode variar.
- **Time in Force** aparece em Limit. IOC executa o disponível e cancela o saldo, FOK exige execução integral imediata e GTC permanece até execução ou cancelamento. No Monitor, o prazo do sinal também limita a entrada GTC. O Syfra solicita cancelamento do saldo e aguarda o resultado da corretora. Uma saída IOC ou FOK pode deixar quantidade em posição.
- **Chase** exige GTC. No Monitor, selecione o ajuste de preço durante a revisão da entrada ou em **Actions → Alterar entrada e saída** com o Monitor pausado. No manual, revise a ordem aberta em **Executions → Orders**. A reposição considera o saldo conciliado, o limite autorizado e a confirmação do cancelamento. Uma mudança externa de preço, validade ou tipo interrompe a reposição. Ordens externas aparecem apenas para consulta.
- O formulário do Monitor permite revisar as duas pernas para novas posições. O stop de proteção mantém seu próprio método. Os controles novos dependem da capacidade publicada pelo executor. Consulte o [contrato de ordens da BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md).

### Reprodução e implantação

A referência é Syfra `ae85dd2` com zustmme `71e9588`. As mudanças do worker estão também em [sweep-v6-bingx.patch](../../research/runtime/sweep-v6-bingx.patch) para instalações separadas. Confira a aplicação com `git -C ../zustmme apply --reverse --check "$PWD/research/runtime/sweep-v6-bingx.patch"`. Na atualização coordenada, controlador e Monitor precisam anunciar `sweep_v6_bingx_protocol=1`. O executor deve publicar `bingx_order_types_worker` no heartbeat atual. O código preserva o histórico e migra a restrição de validade dos tickets mantendo os identificadores e os vínculos.

Com Python 3.14, Node 22, QuantInsight e o ambiente local do AlgoMaker 0.0.219, execute as verificações offline em diretório temporário. Os testes usam relógios simulados. O ensaio de pesquisa usa 389 candles sintéticos de 15 minutos e decisões financeiras controladas para isolar a entrega. A aprovação no simulador não mede rentabilidade nem confirma fills reais.

```sh
npm run validate -- plan --base HEAD
python3 -B -m unittest research.tests.test_targets research.tests.test_sweep_v6_pipeline
python3 -B -m unittest discover -s execution/tests
npm test
npm run build
npm run validate:matrix
python3 -B -m validation run --base HEAD
```

Confira o relatório sanitizado em `.state/validation/v1/`. Após a integração, verifique por fechamento o vínculo entre recibo, lado, variante, validade, ordem e fills. Observe duplicações, cancelamentos sem confirmação, divergências de saldo e proteção do remanescente. Para recuar, preserve o executor compatível enquanto houver posições, proteções, pedidos FOK ou reposições pendentes. Retorne os componentes em conjunto à referência após conciliação, mantendo o banco migrado, as campanhas e o histórico. Não restaure um banco anterior sobre execuções mais recentes.

**Voltar à v5.** Escolha uma campanha v5 em Campanhas salvas ou crie uma pesquisa com `zustmme.bybit.pivot_sweep.v5` e sem os três campos específicos da V6. As identidades e os arquivos das duas versões ficam separados. A instalação do código preserva as seleções atuais. Para uma nova campanha V6, o controlador e o Monitor da carteira precisam anunciar `sweep_v6_protocol=1` na próxima recarga programada.

## Implementação e auditoria

- **Syfra** registra a configuração e aplica o [adaptador do Factory](../../research/sweep_factory.py) no processo de mineração. Os registros antigos permanecem no disco. Ao retomar uma campanha, o Syfra reaproveita os contratos concluídos e publica apenas as saídas da versão solicitada.
- **zustmme** concentra o filtro em `sweep_v6.py`. O Factory usa os próprios `SweepDetector` e `PivotClusterSource` da QuantInsight em um fluxo fechado, consecutivo e sem revisões, com publicação simulada no fechamento. O Monitor preserva o `StructureJournal` e os cortes `as_known`. Ambos passam por `strategy_rules.evaluate_pair` antes do filtro.
- **QuantInsight e AlgoMaker 0.0.219** mantêm as implementações instaladas. A leitura nativa de colunas faz coerção para float. A regra usa as strings decimais e a grade exata antes dessa etapa. Apenas os dois resultados direcionais e suas validades chegam aos indicadores da V6-A. A versão anterior permanece disponível como pesquisa independente.
- **Executor** conserva os limites, o roteamento e as estratégias em uso. A simulação Paper mantém as próprias convenções de spread, custos, cronologia e execução.

A identidade de um sinal é `bybit:LAST:<contrato>:15m:<abertura UTC em ms>:<lado>`. A versão e a saída integram a identidade da campanha e da candidata. Dentro de `campaigns/<id>`, consulte `results/<símbolo>.json` para cada contrato e `evidence/<símbolo>.json.gz` para os recibos, OHLC, zonas, disponibilidade, vínculos com fills, funding e equity. O campo `cluster_distance_atr` mede a distância do fechamento à zona operacional. A recuperação usa a borda superior no long e a inferior no short. A memória mede a distância do extremo do candle a outro pivô intacto.

Os pivôs operacionais permanecem 20/20, cinco por lado, validade 48. A memória usa novas confirmações 5/5 da mesma fonte, inclusive empates, e retém o próprio conjunto por 192 candles. O pavio invalida apenas ao ultrapassar. Novas confirmações valem a partir da próxima abertura e dependem dos horários de recebimento. O denominador é o ATR14 anterior. A V6-B apenas descreve os eventos.

## Verificação local sem ordens

Com o AlgoMaker 0.0.219 e o QuantInsight Lite locais, use os seguintes comandos.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD"
python3 -B -m unittest research.tests.test_sweep_v6_pipeline research.tests.test_campaign_results
node_modules/.bin/vitest run --pool=threads src/strategies/SweepV6.test.tsx
```

A referência anterior ao ajuste é `595852a` com as alterações locais de dimensionamento. O teste usa candles sintéticos de 15 minutos, congela o corte do catálogo e valida os dois lados, o veto, o piso de operações, a observação V6-B e a paridade com o Monitor. T8 e T16 geram dois livros por contrato avaliado. A opção `all` gera três. Os recibos identificam o evento de cada execução e as evidências registram `sweep_factory_source`.

Na primeira campanha após a atualização, confira as chaves de `accounting` em uma evidência nova e a quantidade de saídas no recibo. Uma segunda estratégia por saída ou a reaparição do painel de comparação indicam regressão. Em caso de recuo, restaure o adaptador e a interface juntos na próxima janela de manutenção, preservando os dados e os processos responsáveis pelas posições. Use uma campanha independente para repetir a pesquisa em outra revisão.
