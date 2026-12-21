# Syfra Windows · desenvolvimento, validação e publicação

## Quando agir

Desenvolva a lógica compartilhada no Linux. Mantenha as adaptações do Windows em dia enquanto as mudanças se acumulam. **Ao fechar um lote funcional, entregue o ZIP local validado e os dados para publicá-lo.** O operador decide quando transferir e instalar. A preparação do pacote não exige conexão com o servidor.

- Durante uma mudança, confira se o novo código, dependência, configuração ou recurso chega à distribuição e ajuste a adaptação e os testes no mesmo trabalho.
- Feche o lote quando o operador pedir sincronização, migração, atualização ou pacote, ou quando concluir um conjunto coeso de mudanças destinadas ao Windows. Inclua as alterações acumuladas desde a versão instalada. Uma correção isolada pode justificar uma entrega. Evite criar uma versão a cada edição ou impor um número de commits.
- Se já existe um pacote correspondente e `verify` passa, reutilize-o. Se algum insumo ou revisão mudou, refaça o build e valide novamente. Documentação isolada dispensa recompilação se a identidade efetiva permanecer válida.
- Não publique, reinicie serviços, altere contas, inicie campanhas ou habilite negociação por consequência do build. Uma solicitação explícita de deploy autoriza as etapas técnicas correspondentes no destino indicado. A autorização financeira continua separada.

Use o [guia operacional](deployment/README.md), os [destinos privados](deployment/README.md#destinos-do-windows), a [homologação](HOMOLOGACAO.md) e as [regras de validação do Syfra](../syfra/AGENTS.md). Para o servidor, use `release.json` e `deployment/`. O `syfra.exe` da raiz, `preview.json` e os instaladores da prévia portátil seguem outro ciclo.

## Identificar o lote

Execute os comandos a partir da raiz de `syfra-windows`. Verifique o estado Git, inclusive arquivos novos e modificações sem commit, nas quatro origens lidas por `deployment/release.py`.

| Origem no manifesto | Caminho padrão | O que conferir |
|---|---|---|
| `syfra` | `../syfra` | Interface, rotas, pesquisa, execução, diagnósticos e validação |
| `zustmme` | `../zustmme` | Factory, Monitor, ledger, perfis e controle de workers |
| `quantinsight` | `../quantinsight-lite` | Pacote Python, sinais, preços e estrutura de mercado |
| `syfraWindows` | Esta pasta | Adaptadores, serviços, instaladores, motor e empacotamento |

Na raiz do Syfra, execute `export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"` e `export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"`. Preserve a edição Lite também no runtime do AlgoMaker. Resolva `SYFRA_STRATEGY_RUNTIME_DIR` quando definido. Use os mesmos caminhos no plano, build, verificação e envio. Preserve o trabalho em andamento. Evite copiar diretórios inteiros, usar stash ou limpar worktrees para construir.

1. Identifique os IDs efetivos de backend e frontend pelo registro de instalação mais recente em `.state/evidence/` na máquina de operação ou pela saúde do destino quando a consulta estiver autorizada. Registre se a referência é histórica ou desconhecida. O último ZIP local pode nunca ter sido instalado.
2. Compare `sources` do manifesto de referência em `artifacts/syfra-windows/<versão>/reports/<releaseId>/manifest.json` com `release.snapshot()` e depois com o manifesto gerado. Examine revisão, indicador `dirty`, `contentSha256` e diferenças por arquivo em `inputs`. Revise inclusões, exclusões e alterações de esquema, dependências e destinos. Se o frontend instalado tiver outro ID, confira os assets dele separadamente.
3. Identifique trabalhos incompletos no lote. Se houver edições simultâneas, estabilize os insumos ou use cópias isoladas dos arquivos declarados, sem estado privado. Preserve a correspondência entre os quatro conjuntos de fontes, o pacote e a futura execução de `verify`. Nunca edite o manifesto para forçar uma correspondência.

## Portabilidade e dependências

- Centralize as regras no Syfra, no worker e no QuantInsight. Descubra capacidades pelo catálogo do AlgoMaker instalado antes de criar processamento quantitativo. Preserve parâmetros, custos, origem dos sinais, relógio, carteira, ambiente e critérios de decisão em pesquisa, Factory, Monitor e execução.
- Aplique as adaptações à cópia temporária por `deployment/adapt.py`, `deployment/compile.mjs` e `deployment/release.py`. Se o trecho de origem mudou, reveja o contrato e acrescente um teste. Mantenha os erros de correspondência do adaptador. Evite editar arquivos dentro de releases instaladas.
- Confira `product_input`, `expected_members`, `ADAPTED` e `REQUIRED` em [validation/windows_archive.py](../syfra/validation/windows_archive.py). Para módulos ou assets novos confira também a cópia, o bundle e os consumidores. Teste os bytes adaptados e a execução da função entregue. Um arquivo existir no Linux não garante inclusão no Windows.
- Confira versões e hashes em `release.json`, `tools/windows_node.py`, `deployment/requirements.in`, `deployment/requirements.lock` e nos instaladores. O ZIP inclui Node x64, interface compilada, backend, fontes do QuantInsight, workers, serviços e instaladores. Em ambiente novo o servidor precisa de PowerShell 5.1 x64, .NET Framework 4.8, NTFS, CPython 3.11 x64 e acesso aos pacotes e wheels fixados. O instalador cria o venv, instala QuantInsight e valida o wheel licenciado do AlgoMaker. Registre dependências externas e licenças que ainda precisam ser provisionadas.
- No Codex, verifique **`codex.exe` e `codex-code-mode-host.exe`** da mesma versão, com SHA-256 e assinatura da OpenAI. Teste instalação limpa, reparo de CLI incompleto e recusa de arquivo divergente. O login do ChatGPT pertence ao serviço do Syfra e é configurado pelo RDP. Preserve DPAPI, ACLs, escopo MCP e perfis descartáveis. A presença do CLI e o login são verificações distintas.
- Integre novos workers ao supervisor e aos controles gerais Ligar, Desligar e Reiniciar, com confirmação, aviso sobre ordens e posições abertas e painel disponível para religar. Teste locks, gravação atômica, retomada após falha, revisão de política e isolamento entre contas.
- Exclua credenciais, sessões, chaves de ativação e acesso, `.env`, bancos, WAL, logs privados, `.state`, perfis de operador e ambientes virtuais de toda distribuição e evidência. Inclua os textos de licença e os avisos públicos de cada componente, inclusive a MPL-2.0 do arquivo de Market Structure Shift. Use simulações e pastas temporárias para testes.

## Preparar e verificar no Linux

Use Git, Python 3.11+, Node e npm compatíveis com o projeto. Se as dependências estiverem ausentes ou divergirem do lock, execute `npm ci` no Syfra. O build usa o cache verificado de Node Windows em `artifacts/cache` ou `SYFRA_NODE_ARCHIVE` para um arquivo local.

```bash
(cd ../syfra && npm run validate -- plan --base HEAD)
```

Siga o [guia de validação contínua](../syfra/docs/validacao/validacao-continua.md). Use a revisão adequada para mudanças já commitadas. Execute os testes do impacto e compare entradas idênticas, incluindo comportamento esperado, fronteiras e falhas. Rode `npm run validate:matrix` no Syfra ao alterar contratos comuns. Registre lacunas do plano. O código 2 indica pendências e exige examinar o relatório. Continue as verificações independentes.

Para gerar um novo candidato, execute o bloco abaixo em Bash. Se só estiver conferindo um candidato existente, omita a linha de build.

```bash
set -euo pipefail
./deployment/build-windows.sh
candidate=$(python3 -B deployment/release.py verify)
mapfile -t fields <<< "$candidate"
test "${#fields[@]}" -eq 4
archive=${fields[0]}
release_id=${fields[1]}
out=$(dirname "$archive")
(cd "$out" && sha256sum -c SHA256SUMS)
for file in manifest.json validation-report.json SHA256SUMS
do
    cmp "$out/$file" "$out/reports/$release_id/$file"
done
printf '%s\n' "$candidate"
(cd ../syfra && python3 -B -m validation run --archive "$archive" --fresh)
```

O verificador imprime, em ordem, caminho absoluto do ZIP, ID, SHA-256 do ZIP e SHA-256 de `deploy.ps1`. Confira `technical=pass`, `distribution=pass` e `authorization=none` no relatório do arquivo. O build inclui typecheck, Vite, Vitest, testes Windows, recuperação, contratos simulados e integridade. Confira o resultado real de cada etapa. Execute também a validação do conjunto de alterações a partir de `../syfra` com `python3 -B -m validation run --base HEAD --archive "$archive"` usando o caminho absoluto obtido acima. Separe as pendências quantitativas ou operacionais do resultado do ZIP.

Para alterações de instalação e publicação, execute também os testes aplicáveis com PowerShell disponível no Linux ou em Windows de teste.

```bash
python3 -B -m unittest discover -s deployment/tests
python3 -B -m unittest discover -s tests -p test_envio_windows.py
pwsh -NoProfile -NonInteractive -File deployment/tests/destination.ps1
pwsh -NoProfile -NonInteractive -File deployment/tests/codex-install.ps1
pwsh -NoProfile -NonInteractive -File tests/factory-limit.ps1
```

## Entregar o pacote

Preserve o ZIP em `artifacts/syfra-windows/<versão>/` e o conjunto de `manifest.json`, `validation-report.json` e `SHA256SUMS` em `reports/<releaseId>/`. Os três arquivos no diretório principal acompanham o candidato mais recente. Não substitua versões anteriores nem misture relatórios de IDs diferentes. Para cada lote, registre junto ao relatório uma nota sanitizada com os seguintes itens.

- Referência instalada, alterações incluídas por origem, riscos de migração, destino e tipo de atualização.
- Caminho do ZIP, ID, hashes, versões do runtime, comandos usados, resultados, pré-requisitos e lacunas.
- Situação de validação local, transferência, instalação, prova nativa, reconciliação e autorização, separadamente.
- Próximo comando correto, observação após instalação e reversão compatível. Preserve os auxiliares de diagnóstico necessários junto à documentação quando estiverem fora do ZIP.

Uma troca de frontend só é elegível se o `backendSha256` do candidato coincidir com o do backend instalado. Caso contrário prepare atualização completa. Se o build ou a verificação falhar, corrija a origem, gere outro candidato e repita os testes. Nunca apresente um ZIP anterior como resultado do lote atual.

## Publicar somente quando solicitado

1. Confirme o destino no arquivo privado `.state/targets.json`. Compare o ID e os hashes com `python3 -B deployment/release.py verify`. Use o usuário comum apenas para envio. No host compartilhado confira todos os pools IIS obrigatórios. Preserve as ACLs e a verificação da identidade SSH.
2. Para enviar somente o ZIP, use `SYFRA_WINDOWS_TARGET=dedicado ./deployment/deploy-lightsail.sh --stage-bingx`. Verifique o SHA-256 remoto. A instalação elevada pelo RDP segue o [procedimento em pasta protegida](deployment/README.md#envio-sem-elevar-o-usuário-ssh). O envio não instala. Uma sessão SSH administrativa autorizada permite usar `--preflight`, `--status`, `--smoke`, `--frontend` ou `--bingx` conforme a operação. Sem argumento o script inicia um deploy completo.
3. Antes de uma troca, confira serviços, versões, intenção de energia, campanhas, pesquisas pendentes, saúde, espaço, locks, carteiras, ordens, posições e proteções. **O cadastro BingX ou histórico Live pode bloquear a troca completa mesmo em observação.** Respeite `deployment/service/guard.py`. Prepare reconciliação e transferência da responsabilidade de execução em manutenção autorizada. Nunca apague estado nem contorne a guarda. Um bloqueio no servidor não impede preparar o ZIP local.
4. Preserve `C:\ProgramData\Syfra` e as releases referenciadas em `C:\Program Files\Syfra`. No perfil dedicado com limite de dois núcleos, mantenha **no máximo dois núcleos físicos no Factory**. Confira a primeira linha de `config\limits.txt`, o manifesto, a afinidade e o perfil efetivo. Teste 1 e 2 aceitos, 0 e 3 recusados e omissão dentro do teto. Preserve os demais limites. Mudança de recursos exige manutenção própria.
5. Após instalação, confira `SyfraSupervisor`, `SyfraWindowsTerminal`, `http://127.0.0.1:17831/healthz`, IDs, `/api/windows`, atalhos, heartbeat e logs. Verifique a prova nativa do motor, licença e importação do QuantInsight no venv do serviço. No Windows de teste, rode `scripts\Test-FactoryMcp.ps1` com `-Mode codex` e `-Mode host` em processos PowerShell próprios. Os modos usam modelo local simulado, CLI real e conta fictícia. Confirme a prévia V6-A com WhatIf sem despacho.
6. Confira Factory e Monitor conforme a intenção da campanha, executor BingX, ambientes VST e Mainnet e vínculo correto da conta. A Bybit Linear fornece sinais. A disponibilidade do executor não concede autorização de negociação. Nunca opere a mesma conta simultaneamente em dois servidores.
7. Em falha preserve evidências, identifique a primeira divergência e confirme quem mantém a gestão das posições. Use `--rollback` somente com par anterior compatível, autorização e guardas satisfeitas. Reverta o código preservando ledger, WAL, históricos, proteções e credenciais. Registre a saúde após a reversão.

## Transferência em observação

O fluxo padrão continua recusando qualquer histórico de execução. Para a troca de um backend com cadastro BingX há uma operação separada e explícita. Use apenas com autorização de manutenção em observação e a versão de origem confirmada. O operador deve aguardar o término sem iniciar pesquisas, alterar contas ou enviar ordens. Verifique o espaço de C pela API DriveInfo, faça backup SQLite no diretório protegido do servidor e confira a integridade. Preserve o acesso do operador e o limite de dois núcleos.

1. Confirme no servidor que todas as contas são da BingX, estão em observação, reconciliadas e sem posições, ordens, proteções ou requisições pendentes. A campanha precisa estar ociosa, sem pesquisa ou Factory ativo. Uma campanha existente com última ação reset pode conservar o Monitor ocioso. Também é possível preservar a seleção de um Factory concluído com motor compatível quando o Monitor de sinais já confirmou a pausa na mesma revisão e campanha. Confira admissão bloqueada, Paper desativado, ausência de assinaturas de execução, de observadores e de proteções pendentes. Guarde a identidade da seleção e os métodos antes da pausa. Se o Factory concluído também estiver pausado, confira o [procedimento de pausa conjunta](deployment/README.md#manutenção-com-o-factory-concluído-e-o-monitor-em-pausa). O instalador verifica o recibo de pausa do Factory e o de pausa do Monitor na mesma campanha. Preserve ambas as pausas do operador. Não aplique reset para viabilizar o deploy. Em caso de [entrada incerta](deployment/README.md#entrada-da-bingx-pendente-de-conciliação), trate a conciliação antes da troca.
2. Depois da validação e de `--stage-bingx`, use a cópia protegida do ZIP em Program Files. Verifique o SHA-256 do ZIP antes da extração, o de deploy.ps1 antes da execução e o resultado de preflight.ps1 -Standalone. O ZIP deve se chamar `<releaseId>.zip` ao lado dos dois scripts. Use o PowerShell elevado e os valores exatos do recibo. O parâmetro de transferência recebe o ID do backend instalado. O destino é o candidato recém-verificado.

   ```powershell
   & "$stage\deploy.ps1" -Action full -ReleaseId $destino -Hash $sha256 -Standalone -EnableBingX -TransferObservedFrom $origem
   ```

3. A guarda compara conta, revisão, política, campanha e intenção de energia antes da manutenção, após bloquear novas solicitações e depois da parada. Revalida ordens e exposição por leitura da corretora antes e depois da parada. Aguarde o resultado. Não contorne a guarda nem altere o estado para fazê-la passar. Se perder a conexão, examine o apontamento e o estado dos serviços antes de tentar novamente.
4. O instalador faz a transição da ponte temporária de alertas em execução após liberar os locks do executor anterior. Na falha da troca tenta restaurar o par anterior e a ponte, preservando o ledger. Confira qual versão está gerindo a conta, a reconciliação, os processos, os dois catálogos, o limite de CPU, o acesso do operador, o Codex e o sino após a troca. Nunca religue uma segunda ponte em paralelo ao leitor nativo. Se a pausa foi feita para esta manutenção, valide a conta e a mesma seleção antes de retomar somente os sinais pelo controlador. Confira a revisão aplicada, o estado `signals_only`, os métodos e a ausência de bloqueios. Preserve pausas anteriores e deixe a autorização financeira com o operador.
5. Um retorno posterior requer autorização própria e compatibilidade do par anterior. A opção de transferência não se aplica a rollback, frontend, contas armadas, posições ou ordens. Não restaure um snapshot antigo sobre o banco vivo. Os comandos acima não autorizam operações financeiras.

## Ponte de alertas de versões anteriores

A [ponte de alertas](scripts/position-alerts/README.md) usa uma revisão explícita local. A transferência em observação preserva a fila e o histórico. Guarde registros de instalações, usuários, endereços e configurações em diretórios locais ignorados pelo Git. Não inclua esses dados nos relatórios públicos.
