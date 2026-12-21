# Do sinal à posição no Syfra

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [consulta de sinais](../operacao/operar-execucao.md#sinais-das-estratégias).

**Guia de implementação para a janela `3:flow → Signals` (`open signals`).** Hoje ela mostra até 100 oportunidades da campanha com lado definido e recibo `PASS`. Para responder “por que não abriu posição?”, a janela precisa mostrar o que o Monitor decidiu no fechamento e o que a carteira ou conta selecionada fez com aquele sinal. [Janela atual](../../src/flow/signals/SignalTape.tsx) · [Projeção atual](../../execution/signal_tape.py)

## O que o operador vê


Para uma campanha com teto de entrada, substitua a instrução de apenas registrar por “Use spread máximo de 6 bps no livro da BingX para novas entradas do Monitor”. O valor aparece na autorização da campanha. O Monitor pode fechar suas posições mesmo quando o spread supera o teto de entrada.

Mantenha **Sinais detectados** como visualização inicial. Acrescente **Avaliações** com uma linha por contrato, fechamento UTC e regra de entrada. Mostre **Long** e **Short** separadamente, com o resultado e o motivo de cada lado. Ao expandir a linha, mostre fonte da zona, horário da avaliação, validade, recibo e variantes elegíveis. Um conjunto de variantes com a mesma entrada compartilha a linha.

| Evidência | Exemplo de texto na janela |
| --- | --- |
| `FAIL` nos dois lados | **Sem sinal** · Não houve rejeição por pavio na zona selecionada. |
| `UNAVAILABLE` nos dois lados | **Long e Short indisponíveis** · Candle recebido após o prazo da decisão. |
| Long `PASS` e recusa gravada pela carteira | **Long detectado → Paper recusou** · A carteira já tinha posição no contrato. |
| Ordem live com execução parcial confirmada | **Long detectado → BingX abriu parcialmente** · Mostrar quantidade executada e horário do fill. |

## De onde vem o motivo

1. **Avaliação.** Leia `monitor/signals.sqlite3 → decisions`, inclusive linhas com `side=null`. A identidade é `(campaign, symbol, bar_end, entry_key)`. Use `original.receipts.long/short` para os resultados e motivos. Guarde o `original.entry_receipt_id` completo para a correlação. O `id` visual da linha é um hash diferente. [Leitor do Syfra](../../execution/signal_tape.py) · Produtor dos recibos (`../zustmme/monitor/paper.py`)
2. **Paper.** No banco da carteira selecionada, procure a observação da variante e seu `paper_entry_reason`. Confirme a abertura com um fill `action=open` da mesma estratégia e com `receipt_id` igual ao ID do recibo **do lado selecionado**. Se a observação antiga só registra `PASS` e falta o fill, exiba **“Sem fill de abertura registrado · motivo não informado”**. O Monitor inspecionado ainda precisa incorporar o patch que grava esse motivo. A verificação de compatibilidade passou. [Correlação existente](../../diagnostics/collect.py) · [Patch do Monitor](../../execution/runtime/paper-entry-diagnostics.patch)
3. **Live.** Vincule o recibo de entrada ao evento em `live_signal_events`. Se houver `PASS` sem evento correspondente, mostre “Sinal detectado · publicação não localizada”. Consulte a decisão por `(account, seq)` e a ordem por conta, campanha, recibo e `purpose=entry`. Mostre a recusa registrada, a ordem pendente ou a execução confirmada. Vincule o fill por conta, símbolo nativo e `orders.venue_id = fills.order_id`. Ordem enviada pode aguardar confirmação. Uma decisão em `observation_details` representa simulação. Sem decisão vinculada, mostre **“Sem registro de execução para esta conta”**. Um erro geral da conta não explica um sinal específico. [Executor](../../execution/engine.py) · [Vínculo entre ordem e fill](../../execution/position_view.py)

## Integração e aceite

Amplie o leitor local `GET /api/strategies/signals` e o detalhe expansível. Mantenha paginação independente para as duas listas. Reconsulte o detalhe por recibo e conta enquanto estiver aberto, pois uma ordem pode receber fill depois. Use os motivos públicos do diário. A consulta deve funcionar em modo somente leitura. [Servidor da janela](../../src/flow/signals/server.ts) · [Motivos públicos](../../diagnostics/messages.py)

Valide com duas variantes no mesmo recibo, lados com resultados diferentes e um sinal que recebe fill parcial após a primeira leitura. Trocar de conta deve atualizar apenas o resultado da execução. Em `signals_only`, informe que o paper estava desativado para aquela barra somente quando houver registro dessa configuração no momento da decisão.
