# WhatIf em /pesquisa

[Documentação](../README.md#referência) · Referência

Acrescente as provas ao pedido, uma por frase. Este exemplo ilustra dois critérios independentes. Os valores pertencem ao exemplo.

> WhatIf eliminatório, remova os 5% melhores trades e exija PF líquido mínimo de 1,10. Prova informativa, remova exatamente os 3 melhores trades e compare com PF > 1,05.

Confira o executor, o modo, a unidade e o operador de cada prova na prévia. A resposta `confirmo` vincula a pesquisa ao perfil preparado. O PF original continua sujeito a `minProfitFactorExclusive`. O manifesto publica `whatIf`, o esquema em `profileSchema.properties.whatIf` e pendências dos processos em `whatIfIssues`.

```json
{
  "whatIf": {
    "tests": [
      {"removePct": 5, "mode": "eliminatory", "minProfitFactor": 1.1, "comparison": "gte"},
      {"removeCount": 3, "mode": "informative", "minProfitFactor": 1.05, "comparison": "gt"}
    ]
  }
}
```

## Qual motor executa a prova

Em 14/12/2026, o [inventário local](../validacao/validacao-historica.md) confirmou `mm-engine 0.0.219`, `whatif.run` autorizado e a assinatura `mm_engine.robustness.api.whatif_run_rpc(params, progress)`. A interface requer `strategy_id`, refaz o backtest nativo e aceita `remove_pct`. Sem ID, um livro externo produziu `KeyError`. Com ID, o RPC ignorou tanto `trades` como `remove_n=1` e aplicou o percentual padrão de 5%. O adaptador de comparação em `validation/native_lab.py` usa a API nativa sobre uma estratégia salva em banco temporário. Uma alteração desse comportamento exige reavaliar a compatibilidade.

O executor de livros do Factory é `Factory.closed_net` versão `whatif@1`. Mesmo um sinal nativo pode usar fills, reversões, lotes, funding e saídas próprios do Factory. Reexecutar uma estratégia por ID perderia essa identidade. A coincidência em uma série nativa comprova a aritmética daquela série. O RPC arredonda o PF a quatro casas e o líquido a centavos. O Factory decide pelo produto cruzado exato antes da apresentação.

## Contrato do livro

- Cada uma das 1 a 32 provas parte das mesmas operações encerradas na ordem do livro. O percentual usa todas as operações e arredonda para cima. A quantidade é um inteiro positivo. Em caso de empate, sai primeiro a operação anterior. A ordenação decrescente por resultado líquido inclui zeros e perdas caso o corte exceda a quantidade de vencedoras.
- O produtor entrega `net_usdt` por fechamento ao `factory/ledger.py`. A extensão compartilhada `zustmme/whatif.py` conserva o tamanho histórico, os preços com slippage, as taxas e o funding já incluídos. A marca da posição aberta fica fora do PF. A prova mantém intactos o livro, o saldo, o drawdown e o ranking originais. Não há simulação de redimensionamento após remover um trade.
- O PF líquido divide os ganhos restantes pelo módulo das perdas restantes. Apenas perdas produzem PF zero. Falta de perdas, livro incompleto, ausência de operações, quantidade impossível ou resto vazio produzem `UNAVAILABLE` com motivo. A prova eliminatória exige mínimo e só admite `PASS`. A informativa registra o resultado sem alterar a aprovação, inclusive com limite ou com dados indisponíveis. Sem mínimo, uma prova informativa calculável registra `INFO`. Use `gte` para mínimo inclusivo ou `gt` para estrito.
- A prova usa o OOS final após congelar a seleção quando aplicável. Em Robustness, com um ponto fixo e OOS reservado, usa somente os fechamentos das validações internas agrupadas, uma vez por janela, sem treino ou cenários perturbados. O recibo de pesquisa identifica o motor contratado. O resultado registra por prova o motor efetivo, a versão, os totais e a decisão. A ausência de candidata ou de execução não conta como prova realizada.
- Para novos produtores, use o mesmo `campaign_screen` ou o adaptador `whatif.evaluate` com resultados líquidos fechados e sinal explícito de completude. A extensão atende também sinais externos, regras compostas e Sweep V6-A. Um estudo agregado sem livro de operações não satisfaz esse contrato.

## Evidências e reprodução offline

No recibo, abra **WhatIf · resultados por contrato**. Selecione um contrato para incluir as estratégias reprovadas. Use **Salvar JSON para Evidências** e abra o arquivo na janela **Evidências**. A exportação geral da campanha contém os totais e as aprovadas. Para arquivos maiores que 2 MB use a exportação por contrato. A janela também aceita o relatório local da validação abaixo.

```sh
python3 -B -m validation.motor --status
npm run validate -- run --fresh --change validation/examples/whatif.json
npm run validate -- plan --base HEAD
npm run validate:matrix
npm run typecheck
npm test
```

O segundo comando registra a revisão, o relógio e os resultados em `.state/validation/v1/<hash>.json`. Os testes de tradução simulam a resposta da IA. A paridade usa 4.320 candles horários sintéticos, semente 12 e o mesmo livro de 861 fechamentos do backtest salvo para comparar 0,1%, 1%, 5%, 5,25% e 80%. Com 5%, ambos retiraram 44 operações, com líquido de 383,72 e PF de 2,1293 na precisão nativa.

A verificação histórica lê o arquivo local de Sweep V6-A com hashes fixados. Usa BTCUSDT, ETHUSDT e SOLUSDT nas três janelas e nas saídas T8, T16 e 3R. Compara todas as entradas dos livros simulados sobre mercado histórico antes e depois de habilitar duas provas informativas. Recalcula os resultados por ordenação inversa e soma independente. O recorte tem 27 livros, 43 operações fechadas e 54 provas. Houve 19 PF calculáveis, 30 provas sem trades, três com quantidade insuficiente, uma sem perdas e uma sem operações restantes. Esse teste verifica a contabilidade. A amostra é retrospectiva e não mede vantagem econômica.

## Operação e reversão

O manifesto é consultado na conta de destino. Se houver processos desatualizados, o pedido fica em **Pesquisa bloqueada** antes da interpretação. Após a atualização, use **Retomar pedido** ou **Reavaliar pedido** em um recibo antigo. Confira a prévia, a conta e o ambiente antes de confirmar. A recarga dos serviços não reenvia a pesquisa.

O Syfra confere os campos explícitos de cada prova, inclusive quando a quantidade foi escrita também por extenso. Na divisão da margem, uma equivalência percentual deve corresponder exatamente a uma parcela do total. Por exemplo, 20 partes iguais correspondem a 5% por posição. Uma porcentagem divergente exige esclarecimento. O limite total autorizado continua valendo.

Controle e Monitor publicam `whatif_source`. A divergência com `whatIf.sourceHash` bloqueia novos pedidos com a prova. A atualização dos processos deve ser programada pelo operador com as proteções em vigor. Monitore divergências de versão, provas indisponíveis, aprovações sem evidência e a correspondência da seleção congelada. Os hashes vinculam conteúdo e revisão, sem conferir autenticidade a arquivos externos. A validação nunca autoriza operações.

Para interromper o uso em novas pesquisas, omita `whatIf`. Mantenha o executor correspondente às campanhas já vinculadas. Para reverter o código, restaure em conjunto as versões compatíveis do Syfra e do worker antes da próxima troca controlada de processos. Preserve diretórios de estado, catálogos, recibos, livros, ordens, posições e proteções. Um worker antigo não interpreta campanhas com provas.
