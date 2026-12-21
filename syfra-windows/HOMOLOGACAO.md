# Homologação do Syfra Windows

## Reprodução

Consulte os [comandos de verificação](AGENTS.md#preparar-e-verificar-no-linux) para reproduzir os testes com transporte simulado. O build valida os contratos do executor, o servidor, as fontes selecionadas e os hashes do pacote. A verificação nativa requer uma instalação de teste em Windows.

- Exercite o fluxo dedicado e o compartilhado com perfis fictícios. Confira a recusa de destinos desconhecidos, pools obrigatórios ausentes ou parados e identidade SSH divergente.
- Use ambientes simulados para alternar contas, pausar o Monitor, conferir a reconciliação e testar a recuperação. A homologação não autoriza negociação.
- Registre os IDs, hashes e o estado da instalação somente no arquivo privado de operação. Guarde o manifesto e a evidência do build em `artifacts/`. Para uma publicação externa, use apenas evidências sanitizadas.

## Referências históricas do produto

As seções a seguir registram o escopo dos testes anteriores. Confira a compatibilidade da versão atual pelo manifesto do candidato e pelo [roteiro de regressão](deployment/README.md#roteiro-de-regressão).

## Auditoria de origem

A prévia 0.1.0-preview.6 reunia launcher WinForms, Node x64 portátil, observação, scripts de Monitor e uma cópia seletiva de revisões Linux com patches. Parte do acompanhamento dependia da sessão do operador. O instalador do servidor foi separado dessa linha. O executável portátil anterior não foi substituído. A distribuição 0.0.1 tem identidade, serviço e estado próprios.

| Componente | Referência da prévia | Base desta entrega | Distância entre os commits |
| --- | --- | --- | --- |
| Syfra 0.1.0 | 3eaa22f | e6c6115145b8fdafa2afc00263ffda20f32d607f | 16 commits, 476 arquivos, +96476 / −3275 |
| Zustmme | 153904a | 325b7686c1ab32a0f42cd5a47e9e547a2c59e3b3 | 9 commits, 77 arquivos, +9569 / −286 |
| QuantInsight 0.1.0 | ecdf601 | 6ea3463ffc47b34e4658708c67bb7640a95f5e39 | 9 commits, 61 arquivos, +5303 / −726 |
| Syfra Windows | aac6518be439deead57760223831e52cff88c024 | Mesmo HEAD, modificações locais do empacotador e do host | Manifesto de cada build |

A contagem é de Git. Alguns recursos já chegavam à prévia por patches. O manifesto registra a revisão completa, a presença de mudanças locais, a versão do componente e o SHA-256 de cada insumo público. As mudanças privadas já presentes no Syfra e resíduos de pytest em QuantInsight ficaram fora do pacote. A validação comum do Syfra foi ampliada localmente. Zustmme e QuantInsight entram sem edições em seus repositórios. Os adaptadores alteram exclusivamente a cópia preparada e interrompem o build se uma âncora de integração mudar. Os guias e o inventário do AlgoMaker serviram de referência.

O Linux de desenvolvimento tinha motor 0.0.219. A referência comparável da campanha usa também um runtime Linux 0.0.223 separado. O venv Windows usa o wheel x64 CPython 3.11 oficial 0.0.223 verificado por hash e extensões nativas. Contratos que exigem 0.0.219, em particular OCC EMA, não receberam substituições de versão. Inventário local de capacidades e verificação MCP não conferem licença comercial.

## Matriz de compatibilidade

| Área | Estado | Escopo e consumidor |
| --- | --- | --- |
| Market, Research, Flow, comandos, Strategy Chart, WhatIf, fita e histórico | Parcial | React, TypeScript e bridges atuais. HTML, JS e APIs autenticados por HTTP. Falta inspeção visual pelo RDP e cobertura de todos os dados externos. |
| Terminal, origem e painel de serviços | Disponível em Paper e BingX | Node exclusivo de loopback. Autenticação de operador, recusas de origem e escopo, revisão otimista, confirmação e persistência. O Terminal permanece disponível com processamento desligado. |
| Factory e Monitor | Parcial | Mesmos contratos, control.sqlite3, seleção e carteira em NTFS. Prova sintética nativa com spawn e catálogo congelado. Operação licenciada com dados correntes pendente. |
| Strategy Health, Shadow Portfolio, Observe e reconciliação | Parcial | Código compartilhado, testes determinísticos de veto, recuperação, funding e exposição. Sem histórico operacional, observador Live ou coleta autônoma de contas externas. |
| Replay, risco, sizing, custos, posições e ordens Paper | Disponível em simulação | Replay de referência e fixtures. Não há prova de paridade para todas as combinações de estratégias. |
| Databank, importação de estratégias, carteiras e .alg | Parcial | Leitura, revisão, testes enfileirados e progresso persistente. Revalidação com arquivos autorizados, exportação licenciada, margem consolidada e paridade por ocorrência continuam pendentes. |
| /pesquisa, Codex, Claude e MCP | Parcial | Pesquisa e contratos MCP empacotados, capacidades nativas consultadas. O Codex está instalado e tem login dedicado pelo RDP. Faltam a prova do uso real do provedor e a instalação do Claude. Não foi migrada sessão de IA. |
| BingX Mainnet e VST | Executor habilitado | Cadastro em observação, isolamento de chaves e contas, alocação e autorização separadas. Falta prova com credenciais reais. Execução Bybit bloqueada. |
| Catálogos, Observe e timers independentes do Linux | Parcial | O executor agenda os catálogos de contratos comuns entre BingX e Bybit. Permanecem as filas persistentes e o heartbeat. Não há substituto geral para todas as unidades e timers Linux. |
| Diagnósticos, validação e distribuição | Disponível no escopo testado | Logs locais rotativos, SCM, indicadores HTTP e validação offline do ZIP. A matriz integral é acionada no Linux. |
| Reinício de máquina, logoff gráfico e continuidade com campanha licenciada | Pendente | Serviços automáticos na sessão 0 e testes após novas sessões SSH. Reboot só com janela autorizada. |

## Decisões de integração

A árvore React consome os mesmos contratos JSON de controle, pesquisa, diagnóstico e Paper. O servidor compilado pelo esbuild usa o Python do venv e substitui a verificação de peer Linux pela autenticação do operador e validação de origem. A execução BingX depende de habilitação explícita na instalação, cadastro e autorização do operador. A execução Bybit permanece bloqueada. O Supervisor reconcilia a intenção durável do controlador, a revisão de campanha e os locks do Monitor e do Factory. Requisições de pesquisa e testes de importação têm recibos duráveis. O Monitor já detém a responsabilidade por fills Paper e Health. Dois serviços SCM evitam um segundo executor para a mesma carteira.

O host usa identidades virtuais, ACL NTFS, DPAPI local, limites por Job Object, prioridade reduzida para mineração, locks LockFileEx, troca de snapshots com retentativa e leitura de pipes Windows. A parada intencional encerra a árvore de workers e persiste a intenção. Uma queda do processo de serviço aciona a política do SCM. A troca de frontend altera apenas o apontamento de assets quando o hash do backend coincide. Atualização plena e rollback validam integridade, revisão, locks, filas, exposição e destino. A versão anterior pode voltar sem retroceder o livro financeiro.

## Testes reproduzíveis

No Syfra, execute os comandos abaixo a partir do mesmo conjunto de fontes.

```bash
npm run validate -- plan --base HEAD
python3 -B -m validation run --base HEAD --fresh
npm run validate:matrix
npm test
python3 -B -m unittest execution.tests.test_{strategy_health,shadow_portfolio,replay,engine,bingx_sweep_transport,entry_window,bybit_manual_chase,net_paper,sweep_bracket,observe}
```

Resultado em Linux com Node 22.22.1 e Python 3.14.4. Plano e execução técnica passaram. A matriz demonstrou 20/20 contratos comuns, o npm executou 73 testes de validação, 442 do frontend e 7 do gateway. A seleção de execução teve 145 testes. Há sobreposição entre as suítes. O verificador recusou três cópias adulteradas do pacote, com um insumo omitido e hash recalculado, bytes incorretos no servidor Node ou um membro privado fictício.

* Relatório local `ebb8b7d1ed7351e0d17a4ff0dc3e72c07b99c29bb481912c7584032c14092771`.
* Matriz `3631917a3e212950c54c267b4c052f349a0adad89ada741c9fe5e26d2b08f4b2`.

O build executa typecheck, Vite, Vitest, testes dos adaptadores, prova de recuperação e validação do artefato no registro comum. A instalação executa a prova nativa antes da troca. Os mesmos 87 testes de contratos passaram no Linux e no Windows com rede bloqueada e bancos temporários. Incluem entrada expirada, encerramento parcial, idempotência, exposição, falha na reserva, simulações de Bybit e BingX, recuperação, Observe, Health e Shadow. A prova temporária verificou exclusão de segunda instância, início, desligamento persistente, controle com revisão antiga e retomada após recriar o Supervisor. No Windows um worker reconheceu um teste interrompido e preservou os três itens já processados.

## Comparação quantitativa

A referência foi congelada antes da execução. O replay usa os 96 candles fechados de XRPUSDT em 23/11/2026 UTC, 15 minutos, RSI 14 abaixo de 40, compra com 250 de cotação, saída em oito barras, patrimônio inicial 1000, taxa taker 0,00055, maker 0,0002 e slippage de 1 bp. Veja `engine/replay.py` e `engine/fixtures/linux-reference.json`. Conferência exata para instantes, sinais e contagens, tolerância absoluta 1e−8 para floats. O replay manteve as três operações, patrimônio final 995,9785, PF 0,0609 e drawdown de −0,4525%. O veredito econômico do QuantInsight foi FAIL, como esperado.

A prova de campanha separada usa DEMOUSDT recém-listado, inelegível por falta de histórico fora da amostra. O Factory concluiu um item indisponível. O Monitor leu a mesma campanha, sem posição, pendência ou aprovação. O saldo permaneceu 804,25 USDT fictícios. A igualdade de hashes do modelo e da regra confirma essa compilação. Os testes de funding usam eventos simulados. A amostra não demonstra vantagem econômica ou robustez estatística, nem valida a prontidão de contas reais. Autorização financeira ausente.

## Compatibilidade com a prévia e falhas reproduzidas

Durante a primeira instalação, o Python isolado não encontrava o módulo windows_job. O instalador passou a iniciar a prova pelo ponto de entrada do motor que inclui a pasta engine. A falha interrompeu a preparação antes da ativação. A verificação nativa agora cobre o caso. No teste de atualização visual, o esbuild inicialmente incluía um caminho temporário em comentários. Fixar o diretório de compilação na cópia do projeto tornou o hash do backend estável. Dois builds independentes com alteração do título da aba diferiram somente em bundle/dist/index.html.

O teste deliberado de usar o utilitário de Flow da prévia contra os módulos atuais encontrou três respostas 503 e uma dependência de teste ausente. A prévia espera argumentos específicos de seu overlay em read_page e projection e importa um auxiliar que não faz parte do produto atual. Os 26 testes de Node, motor, controles, Flow, verificações de desktop e preparação da prévia passaram com sua árvore fixada, preparada em pasta temporária pelos scripts prepare_execution.py e prepare_monitor.py. A interface 0.0.1 usa os bridges atuais. Não combine o launcher portátil com o runtime ou estado da instalação do servidor.

## Publicação e reversão

Use o [guia de manutenção](deployment/README.md#saúde-e-recuperação). Registre a versão anterior, confira o estado após a troca e preserve os dados atuais em caso de reversão.

# Registro da prévia 0.1.0-preview.6

O launcher abre o workspace **3:flow** com os dados locais da carteira Paper ou conta live escolhida. A sessão do operador continua responsável pelos controles de admissão do Monitor. O serviço de observação permanece disponível separadamente.

O escopo de verificação desta prévia abrange os componentes, a compilação e a integridade do pacote. A homologação ponta a ponta em Windows e a execução live em mainnet permanecem pendentes.

## Registro anterior · 0.1.0-preview.5

A pesquisa Paper suporta o Liquidity Sweep de pivôs em candles nativos de 2h da Bybit. O runtime usa a base fixada do QuantInsight e o patch de 2h cujo SHA-256 aparece na referência Linux. A instalação e o uso de WinForms no Windows Server requerem verificação na máquina de destino.

## Registro anterior · 0.1.0-preview.4

O executável portátil inclui os arquivos do terminal e o Node.js oficial 26.14.0 para Windows x64. No host Linux foram validados a compilação do launcher, o ícone, a versão e o SHA-256 do PE do Node e a extração pelo mesmo código C# usado no Windows. Os testes cobrem aberturas simultâneas, reuso e reparo do cache, detecção de cópia truncada, a abertura do terminal em loopback e as sessões de Monitor com destinos isolados. WinForms e o serviço SCM precisam ser exercitados no Windows Server.

## Registro anterior · 0.1.0-preview.3

Verificações no host de desenvolvimento Linux. O manifesto de cada arquivo em produção está no ZIP, e seu SHA-256 está no arquivo adjacente.

| Área | Verificação |
| --- | --- |
| Aplicativo de desktop | Roslyn compilou WinForms para .NET Framework 4.7.2. Duas compilações produziram o mesmo executável. Validamos PE32+ x64, subsistema gráfico, manifesto e sete tamanhos do ícone Silver Serpent. |
| Pesquisa | A tese percorreu stdin, os contratos de linha de comando de Codex e Claude, o servidor MCP e o perfil de revisão. Usamos processos simulados para os provedores. O teste recusou sucesso alegado pelo agente sem uma proposta e divergência nos critérios pedidos. Com as versões Linux 0.0.219 e 0.0.223 do motor, a ponte consultou o catálogo MCP e obteve uma resposta de capacidades do gerador. |
| Perfil do operador | Compilação da prova de DPAPI, separação das contas, escrita concorrente e validação da URL MCP. As operações de verificação de licença, conta e catálogo MCP foram testadas com dependências simuladas. |
| Campanha | O controlador preparou uma carteira, admitiu um perfil, iniciou o ciclo dos dois workers e recuperou a campanha. Testamos locks, isolamento de destino, carteira nomeada, limites e retomada com fixtures. |
| Motor publicado para Windows | Conferimos o SHA-256 e os módulos binários do wheel oficial 0.0.223. Com a distribuição Linux equivalente, o replay reproduziu as 96 barras e os três trades. A campanha offline confirmou a identidade da campanha entre os dois workers e o saldo da carteira. A versão Windows executa essa prova no servidor antes de iniciar a mineração. |
| Interface | Chrome headless percorreu o rodapé nas versões instalada e portátil. Foram verificados o acionamento do editor, cópia explícita da tese e preservação do texto. |
| Instalação | A validação de manifesto passou no PowerShell do host. O instalador e o launcher passaram pela análise de sintaxe. |

Ainda é necessário exercitar WinForms, DPAPI, SCM e os workers em Windows Server com o venv do operador. O teste de conexão live disponível no desktop é uma leitura autenticada da conta. O fluxo mainnet de envio, fills e recuperação no Windows requer homologação própria. [Roteiro da campanha](engine/desktop-campaign.md)

## Registro anterior · 0.1.0-preview.2

Verificações em 3 de dezembro de 2026, no host Linux de desenvolvimento, em diretórios descartáveis. SHA-256 do ZIP: `b3cb697537b3a8690083a510ab2579c8b004c290187f96f3e46ca85dff06b415`.

| Área | Verificação |
| --- | --- |
| Distribuição | Duas compilações com Node 26.14.0 produziram ZIPs idênticos. Conferidos os 221 arquivos do manifesto. |
| Interface compartilhada | TypeScript e 295 testes passaram. O Chrome percorreu a pausa, edição, gravação e retomada com três destinos de teste. |
| Sessão do operador | O Chrome abriu o arquivo de lançamento local, consumiu o convite e completou o ciclo de controle pelo servidor empacotado. Os sete testes HTTP cobriram observação, origem, reutilização e expiração do convite/sessão, escopo e ações aceitas. |
| Paper | A sessão autenticada exibiu Activity, Fills, Orders e Funding. Verificados ledger indisponível e navegação a 375 px. Passaram 21 testes de ordens simuladas e sinais. |
| Execução e estado | Passaram 53 testes do executor com corretoras simuladas e 14 testes do projeto Windows, incluindo escopo, revisões, métodos, ausência de worker, portfólio e locks entre processos. |
| Installer | Seis scripts passaram pelo parser do PowerShell. O teste do manifesto passou no PowerShell 7 em Linux. |

A sessão RDP, as ACLs, os locks sobre NTFS, a recuperação por SCM e o motor com wheel Windows ainda exigem teste no servidor. As suítes usaram campanhas isoladas e transportes simulados. O [roteiro do Monitor](engine/monitor.md) descreve a prova seguinte no Windows.

## Registro anterior · 0.1.0-preview.1

Verificação em 3 de dezembro de 2026, no host de desenvolvimento Linux x86-64. O ZIP publicado tem SHA-256 `4da0569d314a4178cce82a8cc0228a9047f26ab3b63b7ce82dc0574c1287d9f0`.

| Verificação | Resultado observado |
| --- | --- |
| Build e distribuição | Dois builds com Node.js 26.14.0 a partir de diretórios diferentes geraram ZIPs idênticos byte a byte. Os 23 arquivos do manifesto passaram pela verificação de hash. |
| Interface | Market, Research e Flow navegáveis no Chrome em 1366 × 768 e 1920 × 1080. A amostra de navegação não apresentou erros de JavaScript nem requisições externas. |
| API local | Quatro testes HTTP passaram, cobrindo arquivos públicos, estado de observação, métodos que alteram estado e validação de origem. |
| Motor | O AlgoMaker 0.0.219 executou o replay real no Linux. O comparador usa o resultado arquivado de 96 candles e três trades. Seis testes Python passaram. O wheel Linux foi recusado pela prova Windows. |
| Instalador | Scripts analisados pelo parser do PowerShell 7.4.13. A suíte do manifesto aceitou o pacote íntegro e rejeitou adulteração, duplicatas e caminhos inválidos. |
| Serviço | Compilação x64 do wrapper C# com referências do .NET Framework 4.7.2 e sintaxe C# 5. O binário de teste foi identificado como PE32+ x86-64. |

A instalação em Windows Server, o início via SCM, o logoff, o reboot e a prova do motor Windows ainda aguardam execução no servidor. O roteiro de instalação e os critérios de aceite estão no [README](README.md).
