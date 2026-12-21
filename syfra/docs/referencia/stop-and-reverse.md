# Stop and Reverse no Factory e no Paper

[Documentação](../README.md#referência) · Referência

## Como conferir no Console

No destino Paper com uma carteira escolhida, o texto abaixo prepara a prévia. A resposta `confirmo` inicia uma pesquisa. Para reproduzir a entrega sem iniciar campanha, use os testes da seção de reprodução.

> /pesquisa Use OCC EMA V1 da QuantInsight com QI_OCC_EMA no AlgoMaker. Teste BTCUSDT em Bybit Linear USDT com candles LAST fechados de 15m, EMA 726. Mantenha LONG ou SHORT até o sinal contrário e inverta a posição. Sem piramidagem, saída temporal, stop loss ou take profit. Use 100 USDT por teste independente e o patrimônio disponível após custos. Reserve 90 dias UTC completos fora da amostra além do aquecimento. Exija PF líquido > 1,20 e drawdown máximo < 10% após taxas, slippage e funding da Bybit. Use dois workers e a carteira Paper selecionada.

Confira a carteira, o período exclusivo, os 3.630 candles de aquecimento, os custos por perna e o hash integral. A OCC permite somente o primeiro período solicitado para Paper. Os demais ficam como candidatas históricas. A configuração de exemplo usa uma vaga, 1× em cada ambiente, taxa de 5,5 bps, slippage de 2 bps, spread Paper de até 15 bps e entrada em 30 s. A simulação histórica usa a abertura LAST seguinte. O Paper usa o livro observado a partir da decisão e nova cotação na reentrada. Um movimento entre cotações, a latência e o spread podem mudar preço, lote e aceitação.

Em **Signals → Sinais detectados**, abra o contrato e escolha a carteira do pedido. Confira horário do fechamento, recebimento, decisão, direção desejada e efetiva, quantidade residual, ordem, recibo, preço, nominal e taxa por perna. A atividade da carteira mostra a sequência de decisões. Um fechamento isolado deixa a posição zerada. Um sinal recuperado pode ter sido superado antes da decisão.

## Contrato e extensão

- O worker publica `positionPolicies` com `stop_and_reverse@1.1.0`, protocolo 2 e referência contábil `stop_and_reverse@1.0.0`. Cada processo ativo de controle e Monitor deve publicar `stop_and_reverse_protocol=2` e `stop_and_reverse_version=stop_and_reverse@1.1.0` em seu estado. O pedido fica retomável se algum deles estiver antigo. O envio verifica novamente. Uma mudança de modelo invalida a confirmação. Restaure a versão original para retomar o mesmo pedido ou crie um pedido para a nova versão.
- `exitMode=stop_and_reverse` seleciona a política de posição. `paperExecution.entryMode=market` e `paperExecution.exitMode=market` selecionam as ordens. `opposite_signal` descreve apenas encerrar, sem estratégia habilitada neste catálogo. LONG e SHORT sozinhos preservam a saída do preset. Pedidos conflitantes exigem esclarecimento. Os timers de Sweep e MSS, a proteção SMA e OCC SMMA permanecem separados.
- O núcleo puro `position_policy.decide` recebe um evento confirmado, posição observada, pendências, identidade de origem e impedimentos à admissão. Decide manter, esperar, recusar, reduzir ou abrir. A lógica independe da estratégia, venue, capital e relógio. O produtor separa aquecimento e ausência de pulso de uma lacuna sem dados. Durante uma lacuna sem cobertura o cursor permanece no último corte processado.
- Para integrar outro produtor, registre um `Producer` local em `position_producers.PRODUCERS` com versão suportada, sinal, defaults, adaptador do Factory, módulo de validação e histórico do feed. O adaptador implementa `prepare_model`, `describe` e `evaluate_symbol`, preserva os hashes e envia pulsos a `factory.stop_and_reverse.simulate`. No Monitor, implemente `matches_approval` e `observe` com pulsos em ordem e IDs de origem estáveis. Parâmetros variáveis exigem validação própria no produtor. O teste `two_hour_pulses@1.0.0` registra um produtor temporário de 2h e exercita as duas execuções com a mesma função. Ele não aparece no catálogo operacional.
- O perfil, a estratégia aprovada e o destino devem concordar. As dependências do modelo incluem o núcleo, o registro, o dimensionamento, os adaptadores e as versões do motor e da QuantInsight. Um Monitor incompatível bloqueia novas admissões e conserva o gerenciamento de lotes abertos. Preserve os fontes antigos para reproduzir recibos históricos.

## Recuperação e concorrência

O evento é identificado por carteira, campanha, estratégia, símbolo e ID de origem. As pernas acrescentam `:close` e `:open`. Cada carteira guarda cursor e intenção na mesma transação SQLite. Depois, cada perna grava seu próprio efeito com a ordem e o fill. `observations` preserva as transições e `reversal_events` guarda a última situação por intenção. A projeção em `decisions` atende à leitura de Signals. O caminho de reversão mantém vazia a fila `live_signal_events`.

O lote de origem precisa continuar sendo o mesmo. Parcial, ordem conflitante ou estado desconhecido impedem abertura. O adaptador relê a carteira sob trava, confere ordem preenchida, quantidade, preço, recibo e última saída e exige saldo residual zero. Antes de abrir, verifica a seleção, a pausa, as reservas, vagas, marcação, funding, custos, spread e mínimos. Uma cotação anterior à decisão ou com mais de um segundo exige nova observação. A janela é semiaberta e termina no primeiro entre o fim do prazo e o próximo fechamento. A pausa e o prazo bloqueiam a nova admissão e permitem uma redução válida.

Os eventos recuperados são registrados em ordem de fechamento. Prevalece o último ainda aplicável. Lados conflitantes no último corte impedem execução. Intenções com posição de origem têm prioridade, seguidas do fechamento mais antigo e da chave estável do fluxo. Em reinício, a carteira pode retomar somente a perna pendente. Um recibo legado mantém seu ID. Uma intenção antiga sem vínculo seguro com o lote atual não pode fechá-lo.

## Ensaios sintéticos e resultados

Referências de 13/12/2026 com alterações locais já presentes. Os SHA-256 abaixo são dos inventários de fontes públicos antes da mudança, com a revisão na primeira linha.

| Projeto | Revisão | SHA-256 do inventário |
| --- | --- | --- |
| Syfra | 105c84c | `da55d2bad09dcbffc118a2b5a232317c8d7eea370f55857ce360a75034a38ca5` |
| zustmme | 9540e49 | `865ca8f89807000ecd3d45f26a902d33e3168425fe4ac7056cfc049341d77542` |
| QuantInsight | 0ddacc6 | `acfd260790da7098eecb2336c55bf3233785a6ab6d6c0f6bf1d967622a759054` |

**Paridade histórica.** No controle `OccResearch.simulate()`, 100 USDT, LAST e MARK 100, 5,5 bps de taxa, 2 bps de slippage e passo 10⁻¹², coincidiram as cinco decisões, cinco execuções, custos e todos os saldos. A primeira mudança de recibo ocorre na abertura inicial, cujo ID passa a incorporar o escopo da intenção. A última decisão fica sem próxima abertura. Patrimônio final de 99,6256594466120608740 USDT, taxas de 0,2745193281704991260 e slippage já refletido nos preços de 0,09982122521744. O exemplo oficial de custo zero para diagnóstico continua omitindo o segundo sinal SHORT às 04h45 UTC no backtest nativo do AlgoMaker 0.0.219. O Factory confere `compute_indicators` com o replay da QuantInsight e usa seu próprio livro para aprovação.

**Lacuna.** BTCUSDT em 01/01/2026 UTC, EMA 3, 15 barras a 100 antes de 00h00 e fechamentos 101, 97 e 105. A referência em bloco perdia os dois primeiros eventos a partir de 00h15. A candidata preserva os mesmos três IDs da leitura unitária. LONG às 00h15 e SHORT às 00h30 ficam superados. O LONG das 00h45, recebido 500 ms depois, abre uma vez se zerado, mantém um LONG existente e expira sem abrir se recebido com 31 s. Nenhum fill é retroativo.

**Linha do tempo da reversão.** O produtor de 2h começa zerado. Às 02h00 UTC abre LONG, às 04h00 mantém, às 06h00 fecha LONG e abre SHORT e às 08h00 fecha SHORT e abre LONG. Com preços iguais a 100, atraso Paper de 500 ms, quantidade em passos de 0,001, taxa de 5,5 bps, slippage, spread e funding zero, os cinco fills dos dois adaptadores coincidem em preços, quantidades e taxas. Duas operações encerradas e um LONG aberto. Saldo final de 99,725495 USDT.

**Linha do tempo da recusa.** Em outro teste, LONG às 02h00. Às 04h00 o sinal SHORT tem bid 100 e ask 101. A saída reduz o LONG a zero pelo bid. A nova entrada excede o limite de 15 bps. O resultado é “LONG encerrado. SHORT recusado por spread. Posição zerada.” Somente a perna de saída tem fill. O mesmo ID não autoriza reabertura ao normalizar o spread.

**Dimensionamento isolado.** Carteira de 100 USDT e uma vaga. Entrada a 100, inversão a 99, passo 0,001, taxa de 5,5 bps por perna e demais custos zero. A margem inicial e a taxa de entrada cabem juntas no orçamento. Cada quantidade é arredondada para baixo.

| Paper de teste | Primeiro lote | Após encerrar, USDT | Lote SHORT | Nominal, USDT | Margem, USDT | Caixa após taxa de abertura, USDT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1× | 0,999 | 98,89165945 | 0,998 | 98,802 | 98,802 | 98,83731835 |
| 10× | 9,945 | 88,96651975 | 8,937 | 884,763 | 88,4763 | 88,47990010 |

O controle 10× exercita somente o dimensionador Paper. A OCC publicada continua a 1× no backtest e no Paper. O simulador recusa backtest alavancado porque faltam manutenção, faixas por contrato e liquidação. Não se estimou benefício econômico ou rentabilidade futura.

## Reprodução e observação

Use as variáveis de ambiente de [OCC EMA V1](occ-ema-v1.md#reprodução-offline). O teste dedicado executa processos distintos. O verificador comum `position-policy` executa as mesmas etapas no filho offline, com compilação local e pool de threads. O transporte de interpretação e os dados de mercado são simulados.

```bash
npm run validate -- plan --base HEAD
python3 -B -m unittest research.tests.test_occ_pipeline research.tests.test_validation
python3 -B -m unittest discover -s research/tests
../zustmme/ops/start-worker.sh occ-example
(
  cd "$SYFRA_STRATEGY_RUNTIME_DIR"
  for role in factory monitor ops .; do
    PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD/$role:$PWD:$QI_EXTRA_PACKAGES" \
      "$ALGOMAKER_PYTHON" -B -m unittest discover -s "$role"
  done
)
npm run typecheck
npm test
npm run validate:matrix
work="$(mktemp -d)"
python3 -B packaging/macos/build_zip.py --output "$work/syfra.zip"
python3 -B packaging/macos/build_zip.py --verify "$work/syfra.zip"
python3 -B -m validation run --base HEAD --archive "$work/syfra.zip"
```

A cada fechamento e reinício, conte IDs distintos por carteira e campanha em `reversal_events`. Separe `recovered`, `superseded`, `entry_window_expired` e pendências com `terminal=false`. Compare a contagem com o replay por símbolo e fechamento para achar sinais sem decisão. Confronte pendências com o lote de origem, `attempts`, ordens e fills. Investigue recibos repetidos, posições divergentes após o último evento e qualquer abertura antes da saída. Para duas pernas confirmadas meça a diferença de `executed_ms` e acompanhe mediana e p95 por sessão. Revise diariamente lacunas, mudanças de versão e custos. São consultas de auditoria, sem alerta automático configurado.

**Recuo.** Mediante decisão do operador, bloquear novas admissões pelos controles existentes e manter o gestor local até conciliar lotes, proteções, ordens, funding e pendências. Parar o Monitor interrompe a gestão local. Preservar SQLite e seus arquivos auxiliares, recibos, perfis, arquivos de mercado e executáveis compatíveis. Só voltar à versão anterior após verificar que ela conhece todas as pendências, ou após drená-las. Não usar Reset Factory como reversão.

**Escopo operacional.** A entrega é local. Nenhum processo foi recarregado ou autorizado para negociar. Uma futura homologação Bybit precisa validar modo de posição, identificador de posição, redução exclusiva, IDs de cliente, reconciliação e tamanhos por contrato. Na BingX é preciso validar também o mapeamento USDT-M, lado, alavancagem e margem autorizadas por conta. Ambos exigem transporte simulado com parciais, falhas e reconexão, cancelamento seguro de proteções, custo real, verificação de saldo e autorização própria para reentrada.
