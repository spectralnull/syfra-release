# Integração das versões anteriores dos workers

[Documentação](../README.md#histórico) · Histórico

> As sequências abaixo registram a migração de instalações antigas. Incluem patches para outros repositórios, reinício de serviços e publicação de política. Consulte a [configuração atual](../arquitetura/visao-geral.md#configuração-e-estado) e as [instruções do console](../operacao/operar-pesquisa.md#instalação-e-configuração) antes de avaliar a compatibilidade de uma instalação. Este registro não autoriza alterações operacionais.

## Carteiras Paper e publicador

O checkout de desenvolvimento onde a integração foi instalada já possui esses arquivos. Para instalar sobre **outra cópia compatível** da versão anterior do Monitor, pare o serviço na sua janela de manutenção, confira o diff dos patches e execute a partir da raiz do syfra. A ordem abaixo preserva as configurações e os bancos existentes.

```sh
git -C ../zustmme apply --check "$PWD/execution/runtime/paper-wallets.patch"
git -C ../zustmme apply "$PWD/execution/runtime/paper-wallets.patch"
git -C ../zustmme apply --check "$PWD/execution/runtime/publish-signals.patch"
install -m 644 execution/signal_outbox.py ../zustmme/monitor/signal_outbox.py
git -C ../zustmme apply "$PWD/execution/runtime/publish-signals.patch"
```

Reinicie o Monitor atualizado com o supervisor habitual do seu runtime.

## Integração de pesquisa

A sequência histórica usa o checkout original do QuantInsight. Para o ambiente atual, consulte [QuantInsight Lite](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite).

Para instalar em outra cópia compatível dos workers, valide os patches contra os arquivos atuais. Eles pressupõem o controlador paper e o runtime de carteiras já instalados. Execute os comandos a partir da raiz do syfra.

```sh
workers="${SYFRA_STRATEGY_RUNTIME_DIR:-../zustmme}"
quant="${QUANTINSIGHT_ROOT:-$HOME/Projects/quantum/quantinsight}"
git -C "$quant" apply --check "$PWD/research/runtime/quantinsight-screen.patch"
git -C "$workers" apply --check "$PWD/research/runtime/research-workers.patch" "$PWD/research/runtime/research-controller.patch"
git -C "$quant" apply "$PWD/research/runtime/quantinsight-screen.patch"
git -C "$workers" apply "$PWD/research/runtime/research-workers.patch" "$PWD/research/runtime/research-controller.patch"
git -C "$workers" apply --check "$PWD/research/runtime/research-receipt.patch"
git -C "$workers" apply "$PWD/research/runtime/research-receipt.patch"
git -C "$workers" apply --check "$PWD/research/runtime/research-window.patch"
git -C "$workers" apply "$PWD/research/runtime/research-window.patch"
git -C "$workers" apply --check "$PWD/research/runtime/algomaker-execution-policy.patch"
git -C "$workers" apply "$PWD/research/runtime/algomaker-execution-policy.patch"
git -C "$workers" apply --check "$PWD/research/runtime/prepare-research.patch"
git -C "$workers" apply "$PWD/research/runtime/prepare-research.patch"
git -C "$workers" apply --check "$PWD/research/runtime/algomaker-leverage-default.patch"
git -C "$workers" apply "$PWD/research/runtime/algomaker-leverage-default.patch"
git -C "$workers" apply --check "$PWD/research/runtime/technical-search.patch"
git -C "$workers" apply "$PWD/research/runtime/technical-search.patch"
git -C "$workers" apply --check "$PWD/research/runtime/position-slots.patch"
git -C "$workers" apply "$PWD/research/runtime/position-slots.patch"
git -C "$workers" apply --check "$PWD/research/runtime/factory-reset.patch"
git -C "$workers" apply "$PWD/research/runtime/factory-reset.patch"
git -C "$workers" apply --check "$PWD/research/runtime/entry-window-duration.patch"
git -C "$workers" apply "$PWD/research/runtime/entry-window-duration.patch"
git -C "$workers" apply --check "$PWD/research/runtime/sweep-wick-bracket.patch"
git -C "$workers" apply "$PWD/research/runtime/sweep-wick-bracket.patch"
git -C "$workers" apply --check "$PWD/research/runtime/paper-factory-execution.patch"
git -C "$workers" apply "$PWD/research/runtime/paper-factory-execution.patch"
git -C "$workers" apply --check "$PWD/execution/runtime/bybit-paper-orders.patch"
git -C "$workers" apply "$PWD/execution/runtime/bybit-paper-orders.patch"
git -C "$workers" apply --check "$PWD/research/runtime/monitor-admission.patch"
git -C "$workers" apply "$PWD/research/runtime/monitor-admission.patch"
git -C "$workers" apply --check "$PWD/execution/runtime/monitor-order-methods-paper.patch"
git -C "$workers" apply "$PWD/execution/runtime/monitor-order-methods-paper.patch"
git -C "$quant" apply --check "$PWD/research/runtime/quantinsight-sweep-2h.patch"
git -C "$quant" apply "$PWD/research/runtime/quantinsight-sweep-2h.patch"
git -C "$workers" apply --check "$PWD/research/runtime/sweep-timeframe-2h.patch"
git -C "$workers" apply "$PWD/research/runtime/sweep-timeframe-2h.patch"
git -C "$workers" apply --check "$PWD/research/runtime/sma-crossover-2h.patch"
git -C "$workers" apply "$PWD/research/runtime/sma-crossover-2h.patch"
git -C "$workers" apply --check "$PWD/research/runtime/mss-compounding.patch" "$PWD/research/runtime/market-structure-shift.patch"
git -C "$workers" apply "$PWD/research/runtime/mss-compounding.patch" "$PWD/research/runtime/market-structure-shift.patch"
git -C "$workers" apply --check "$PWD/research/runtime/mss-paper-execution.patch"
git -C "$workers" apply "$PWD/research/runtime/mss-paper-execution.patch"
git -C "$workers" apply --check "$PWD/research/runtime/sweep-v6.patch"
git -C "$workers" apply "$PWD/research/runtime/sweep-v6.patch"
```

Para instalar a pausa independente sobre um runtime que já inclui as ordens Paper da Bybit, comece em `monitor-admission.patch` e aplique em seguida `monitor-order-methods-paper.patch`. Na próxima recarga dos workers, o supervisor e o Monitor passam a publicar `monitor_control_protocol: 1`. O Monitor Paper também publica `monitor_methods_protocol: 1`. A edição em **Actions** passa a valer para as próximas admissões da campanha. Ordens já admitidas mantêm seus prazos e posições abertas seguem a política registrada na entrada.

O supervisor e o Monitor da carteira Paper anunciam `sweep_timeframe_protocol: 1` após carregar a versão com candles de 2h. O recibo da campanha exibe o intervalo escolhido.

## Atualização dos workers e política de campanhas anteriores

Em uma instalação que já tinha os workers Paper rodando, carregue a atualização na troca de campanha, após concluir o gerenciamento das posições e ordens Paper em aberto. Execute o comando a partir do repositório do Syfra. Ele identifica as unidades pelo caminho absoluto do estado Paper.

```bash
paper_root="$(realpath ../zustmme/.state/account-runtimes/paper)"
paper_unit="$(printf '%s' "$paper_root" | sha256sum | cut -c1-12)"
systemctl --user restart "zustmme-control-$paper_unit.service" "zustmme-monitor-$paper_unit.service"
```

Em uma instalação nova, o primeiro início da campanha já carrega a versão instalada.

Se o runtime já tiver `research-window.patch`, prossiga a partir de `algomaker-execution-policy.patch` na ordem indicada. Em instalações que já têm a política publicada e a preparação nativa, aplique `algomaker-leverage-default.patch` seguido de `technical-search.patch`. Depois, carregue o supervisor, o Monitor e o executor atualizados entre fechamentos. Para campanhas compostas, confira `technical_search_protocol: 1` no supervisor e no Monitor. O controlador aceita pedidos do novo preset quando ambos os processos em execução anunciam `live_policy_version: 2` nos respectivos heartbeats. O próximo processo do Factory carrega o código atualizado ao iniciar. O ledger e os checkpoints ficam na pasta de estado.

O manifesto do runtime atualizado anuncia `algoMakerPolicyVersion: 1`, o parâmetro `fixedQuoteUsdt`, a constante `defaults.livePolicyVersion` igual a 2 e o teto `inherited.maxLeverage` igual a 10. A consulta pode ser feita antes de iniciar os workers. O diretório de estado segue `SYFRA_STRATEGY_STATE_DIR`, com padrão `../zustmme/.state`.

```sh
python3 -B "$workers/ops/control.py" --state-dir "${SYFRA_STRATEGY_STATE_DIR:-../zustmme/.state}" capabilities
npm install
npm run dev
```

Se a campanha selecionada já terminou em uma versão anterior, publique sua política a partir do catálogo fixado e do relatório gravado. Execute com o Factory ocioso e o runtime atualizado, partindo da raiz do syfra.

```sh
workers="${SYFRA_STRATEGY_RUNTIME_DIR:-../zustmme}"
state="$(realpath "${SYFRA_STRATEGY_STATE_DIR:-$workers/.state}")"
"$workers/ops/start-worker.sh" publish-policy "$state"
```

O utilitário verifica o ID, a seleção do controlador, o catálogo e o perfil e reconstrói a definição nativa de cada estratégia aprovada. Quando coincidem, publica os termos no relatório atual e no arquivo da campanha. Repetir o comando conserva o resultado. Uma divergência ou uma campanha em andamento impede a publicação. As próximas campanhas publicam a política durante a própria pesquisa. A autorização de ordens continua a cargo do operador.
