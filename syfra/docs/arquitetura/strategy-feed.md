# Factory e Monitor no Syfra

[Documentação](../README.md#arquitetura) · Arquitetura

A mesa de estratégias lê o estado do Factory ALGOMAKERS e os recibos do Monitor paper produzidos com os sinais da QuantInsight. Abra o workspace de pesquisa ou procure Factory e Monitor no launcher.

## Fonte local

Na disposição padrão dos repositórios, `npm run dev` encontra `../zustmme/.state` a partir da raiz do syfra. A leitura funciona mesmo quando o frontend do zustmme está fechado. Para usar a pasta de estado de outra instalação, inicie o syfra assim.

```sh
SYFRA_STRATEGY_STATE_DIR=/caminho/para/.state npm run dev
```

`ZUSTMME_STATE_DIR` também é reconhecida. `SYFRA_STRATEGY_STATE_DIR` tem prioridade. O mesmo vale para `npm run preview` após um build. A configuração aceita arquivo `.env.local` do Vite. Os caminhos são resolvidos no processo Node que serve o syfra.

O navegador consulta `GET /api/strategies/status` na própria origem ao abrir a visualização e a cada cinco segundos enquanto ela está visível. O middleware lê os arquivos publicados pelos processos locais e só envia os campos necessários para a visualização.

| Arquivo dentro da pasta de estado | Uso |
| --- | --- |
| `factory.json` | Campanha, regras, contratos ativos, contadores e aprovações. |
| `monitor/status.json` | Capital, caixa, patrimônio, posições e operações, histórico de marcações, últimas observações, erros, heartbeat e total de estratégias aceitas pelo executor. |
| `campaigns/<campaign_id>/results/*.json` | Avaliações arquivadas da mesma campanha, carregadas sob demanda para o replay. |

O conjunto de estratégias aprovadas vem da lista publicada pelo Factory, com `outcome=PASS` e identificador de campanha correspondente. Os limites de PF e drawdown e a descrição da entrada vêm do perfil.

A órbita usa a geometria da campanha. A mineração tem prioridade e faz uma volta em 7 segundos, com pulsos vermelhos. Com o Monitor ativo e o Factory fora da mineração, o toroide fica prateado e faz uma volta em 16 segundos. Sem atividade, o giro azul leva 80 segundos e usa cerca de 25% menos partículas decorativas. A qualidade é automática. Em caso de lentidão persistente, o Factory diminui a resolução e retira as ramificações das descargas. A preferência do sistema por movimento reduzido mantém a inspeção estática e a atualização dos dados.

A leitura inicial e a primeira leitura após retomar a mesa ou recuperar a conexão estabelecem a referência. Uma nova aprovação confirmada entra no registro imediatamente. Uma descarga vermelho-cobre só aparece com o filamento de origem e a linha correspondente visíveis. Ela acompanha o movimento das janelas e acende a borda da linha, com a mensagem âmbar de aprovação. Há quatro vagas visuais. Aprovações além desse limite, filtradas ou em outra página ficam no registro sem efeitos pendentes.

Na órbita prateada, cada luz representa um ID de estratégia aprovado pelo Factory. O contador de acompanhamento publicado pelo executor continua separado. O tamanho e a luminosidade variam com o PF líquido fora da amostra até o teto visual de 4. A tabela e a inspeção preservam o valor publicado. Uma amostra com menos de dez trades recebe o aviso **Amostra curta**. Ambos são critérios de apresentação.

Filtre o registro por contrato, nome ou ID. O filtro de cobertura BingX, quando disponível, também se aplica à órbita. Clique no cabeçalho **PF** para ordenar. Passe o cursor sobre uma luz, clique nela ou em uma linha para ampliar e use **Próxima no ponto** em sobreposições. As setas horizontais percorrem a lista filtrada. No Canvas, Enter amplia a seleção, as setas verticais inclinam a câmera e Home restaura a orientação. Esc volta à visão geral. Arrastar gira a órbita. **Setup** mostra os dados do mesmo ID, permite navegar e abrir a inspeção, e mantém condições, perfil e recibos publicados.

Consulte [validação do Factory, Monitor e Setup](../validacao/factory-validacao.md) para reproduzir as interações e comparar versões offline.

A interface vincula recibos do Monitor pelo ID da estratégia e da campanha. Quando o Monitor ainda não publicou o recibo de uma variante, o campo fica ausente. Um heartbeat de mais de dois minutos identifica como `stale` um processo que reportou atividade contínua. O estado terminal de uma campanha concluída continua visível.

## Cobertura da campanha

Em **2:research → Monitor**, abra a faixa acima dos contadores para consultar os contratos da campanha. Ela mostra o universo, a origem dos sinais, o destino e o total de elegíveis informado pelo Factory. O traço indica contagem indisponível. O filtro do relatório é independente da busca de estratégias aprovadas.

A faixa aparece quando a campanha publica `stockUniverse`. Abrir a cobertura mantém a órbita do Factory visível. Se a campanha publicar também `contractResults`, o acesso a **Resultados por contrato** fica no rodapé do Factory. Veja o [teste de cobertura no Monitor](../validacao/factory-validacao.md#cobertura-no-monitor).

## Replay de campanha

Na janela **Actions** de **2:research**, **Replay → Reproduzir campanha** consulta `GET /api/strategies/replay` para ler os arquivos de resultados da campanha. Use `open actions` ou o launcher para reabrir os controles. A ordem usa o horário de processamento publicado. Variantes com o mesmo horário usam o ID como desempate. Resultados posteriores ao snapshot e aprovações ainda não publicadas na lista do Factory ficam fora dessa leitura.

O replay usa o mesmo movimento da campanha. Pausar leva a órbita ao giro azul de repouso e chegar ao fim da gravação libera a inspeção no toroide prateado. O relógio mostra a hora do registro e a reprodução avança uma avaliação a cada 1,9 segundo. Os controles permitem pausar, avançar uma avaliação, ir até a próxima aprovação publicada, reiniciar ou voltar à fonte local. Os dois avanços manuais pausam o relógio na avaliação escolhida. A reprodução mantém os serviços independentes e esconde os recibos locais. O replay não recupera a cronologia de recibos do Monitor paper.

Sem um primeiro snapshot, a mesa permanece em modo local e continua consultando o controlador. O botão **Reproduzir campanha** só fica disponível quando a campanha selecionada informa que tem gravação e avaliações. Se a leitura falhar, confira o aviso e tente novamente. Uma falha posterior mantém o último snapshot válido acompanhado do erro.

## Controle dos workers

O middleware usa a CLI `ops/control.py` do repositório irmão. Para uma instalação em outro diretório, defina `SYFRA_STRATEGY_RUNTIME_DIR` com a raiz do runtime e `SYFRA_STRATEGY_STATE_DIR` com a raiz dos dados. No runtime, `ops/start.sh` inicializa a supervisão do Factory e do executor paper. O dashboard anterior pode permanecer desligado. As dependências do motor AlgoMaker e da QuantInsight são as configuradas no runtime.

- `GET /api/strategies/control` traz disponibilidade do controlador, revisão, campanha, intenção persistida, último comando e estado observado do Factory, do executor e da admissão de entradas.
- `POST /api/strategies/control` recebe `action` (`start` ou `pause`), `requestId` (UUID) e `expectedRevision`. HTTP 202 confirma recebimento. O GET seguinte informa a aplicação. Uma revisão obsoleta retorna 409. Repetir a operação com o mesmo ID e conteúdo recupera o recibo.
- `POST /api/strategies/period` recebe `requestId`, `expectedRevision` e `periodEnd` (data atual UTC, exclusiva). A janela de confirmação identifica os 30 dias UTC completos. Os arquivos de cada nova campanha são versionados e a carteira paper é compartilhada.
- A ponte aceita comandos na origem local via loopback. **Pausar Factory + Paper** drena a pesquisa em andamento e bloqueia novos fills de entrada. O executor continua marcando posições, realizando saídas e reconciliando funding. **Retomar Factory + Paper** reutiliza os checkpoints. Pesquisa já concluída mantém seus resultados.

## Carteira e recibos

Em **Settings → Execution → Paper**, crie uma carteira com um identificador e seu capital inicial em USDT. **Create and select wallet** inicializa o ledger e seleciona a carteira para o próximo ciclo do Monitor. **Resume recorded wallet** seleciona um ledger existente com seu caixa, posições, fills e funding. Só a carteira selecionada recebe novas entradas, a partir do próximo fechamento. O Monitor continua acompanhando posições, executando saídas e conciliando funding de cada carteira em segundo plano. O capital por backtest é definido no perfil do Factory.

A carteira histórica **default** conserva o arquivo `monitor/paper.sqlite3` e o aporte original de 1.000 USDT. As carteiras nomeadas ficam em `monitor/wallets/<id>.sqlite3`. O registro `monitor/wallet-registry.sqlite3` guarda a carteira selecionada, a revisão e os recibos de criação/retomada. A CLI `monitor/wallets.py` e o loop do worker usam a mesma trava durante a troca. Se um Monitor antigo ainda estiver em execução, atualize e reinicie o processo antes de selecionar outra carteira. O saldo já registrado continua disponível para leitura.

`GET /api/execution?scope=live` consulta somente o executor live. Quando a interface precisa das carteiras paper, usa `GET /api/execution`. Se o Monitor estiver gravando e o SQLite bloquear a leitura, o syfra tenta ler novamente uma vez. Uma trava persistente, dados inválidos ou falha de leitura continuam visíveis em Logs.

`GET /api/strategies/portfolio` lê apenas o snapshot do executor paper. Funciona antes do primeiro snapshot de pesquisa e durante o replay. O terminal mostra valores ausentes como **—** e identifica o último estado conhecido pelo heartbeat UTC. A variação global é patrimônio menos capital inicial, e o percentual usa o capital inicial como base.

As aprovações pertencem ao Factory. A contagem paper vem da validação do executor. Em **Setup**, a interface associa o recibo individual pelo par campanha e estratégia. Em **3:flow**, **Positions** acompanha a carteira paper e suas posições abertas. **Executions** reúne os fills, as operações encerradas, o funding e os sinais publicados, com a campanha de origem. Os recibos por lado conservam o motivo, o fechamento, a disponibilidade, a validade e a origem da zona. `pivot_proxy` aparece como **Price pivots**.

O [registro histórico da migração para o Syfra](../historico/controle-factory-paper.md) contém o perfil de referência, a sequência de operação e os critérios de aceite.

## Validação local

Na raiz do syfra, `npm test` verifica as projeções da carteira, o controle HTTP, a conexão Bybit com transporte simulado e a migração dos layouts. `npm run build` verifica TypeScript e gera o cliente de produção.

Para testar o runtime com o motor instalado, parta da raiz do Syfra e [confirme a origem do Lite](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite). Ajuste os caminhos para a sua instalação.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
cd ../zustmme
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
engine="${ALGOMAKER_PYTHON:-$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python}"
deps="${QI_EXTRA_PACKAGES:-$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages}"
for suite in ops factory monitor; do
  PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD/$suite:$PWD:$deps" "$engine" -B -m unittest discover -s "$suite" || exit 1
done
```
