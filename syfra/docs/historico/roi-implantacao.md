# Janela de implantação e reversão da saída por ROI

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [saída por ROI](../referencia/roi-saidas.md).

## Escopo do candidato local

Entrega de 17/12/2026. Nenhum destino selecionado, arquivo enviado, instalação, reinício de serviço ou nova autorização Live. O pacote inclui alterações já presentes nas árvores de trabalho, entre elas carteiras importadas, notificações e interface. Conferir o manifesto inteiro antes de escolher o que instalar.

A comparação com o inventário local indicou mudança de backend. A correção exige uma atualização completa, com backend e workers da mesma revisão. Antes de qualquer ação, obtenha a referência da instalação pelo canal privado do operador.

| Origem | HEAD local | Entradas alteradas entre manifestos |
|---|---|---:|
| Syfra | `69e45454f043ee9e49995f4acc322ebf42f9f836` | 82 |
| zustmme | `325b7686c1ab32a0f42cd5a47e9e547a2c59e3b3` | 16 |
| QuantInsight | `6ea3463ffc47b34e4658708c67bb7640a95f5e39` | 0 |
| syfra-windows | `aac6518be439deead57760223831e52cff88c024` | 6 |

Todas as origens estavam com alterações locais. A identidade efetiva está em `manifest.json`, com os hashes por entrada. O ZIP de referência deste lote é `syfra-windows/artifacts/syfra-windows/0.0.1/syfra-windows-0.0.1-20261217181344-1044402e891d.zip`. Use exclusivamente o conjunto `reports/20261217181344-1044402e891d/`.

| Campo | Identidade verificada |
|---|---|
| Release | `20261217181344-1044402e891d` |
| SHA-256 do ZIP | `6252a17a00d64c8c2703f1128bada891d255d82ab1c02c11ce0f45b99ce23fcb` |
| SHA-256 de deploy.ps1 | `2fe8f57a006f39252497e0e3fd506b3e792019eb4d17448dfdd89744ba76cc89` |
| Relatório local do arquivo | `42e015cbc9f9c061078ae315f064229a38a7900f8055bc03c390bfb2449cca5a` |
| Validação do ZIP | Técnica, integridade e distribuição passaram no Linux. Autorização nenhuma |

Na raiz de syfra-windows, o build local utilizou `./deployment/build-windows.sh`, `python3 -B deployment/release.py verify`, `sha256sum -c SHA256SUMS` no diretório do ZIP e comparação byte a byte dos três relatórios. No Syfra, `python3 -B -m validation run --archive "$archive" --fresh` conferiu o conteúdo. Typecheck, Vite, 464 testes de interface, 15 e 204 testes Python do build, verificações simuladas de supervisor, recuperação e isolamento e teste Node passaram. Build no Linux com Node 22.22.1 e Python 3.14.4. O destino requer Node Windows 26.14.0 fornecido no ZIP, Python 3.11 x64, PowerShell 5.1 x64, .NET Framework 4.8, NTFS, wheels e dependências fixadas, incluindo AlgoMaker 0.0.223 licenciado. O replay Linux utilizou 0.0.219. A prova nativa Windows continua pendente.

### Verificação específica do roteamento

Em ambiente de teste, reavaliar o pedido de T8 com TP por ROI e T16 temporal em BingX. O recibo da prévia deve mostrar conta, ambiente, modalidade, percentual, preço de referência e período. Conferir a margem por vaga sem usar o percentual de TP como percentual de alocação. Repetir com e sem WhatIf. Um pedido de stop por ROI ou ATR continua separado. Não confirmar a pesquisa durante essa verificação.

## Procedimento em janela autorizada

1. O próximo comando é `python3 -B deployment/release.py verify` em syfra-windows. Conferir as quatro linhas com a entrega. Qualquer divergência exige revalidar. Solicitar a decisão do operador para o destino, transferência, manutenção e posterior retomada. O arquivo e a validação não autorizam negociação.
2. Inventariar versões, responsáveis pela execução, intenção de energia, locks, espaço, filas, campanhas, pesquisas, ordens, posições, alvos e proteções das contas. Conservar a cópia consistente do estado, inclusive WAL, ACLs, perfis, histórico e chaves protegidas. O operador deve saber que a gestão local será interrompida e que ordens e posições podem continuar abertas na corretora. Não manter dois executores para a mesma conta.
3. Seguir `syfra-windows/AGENTS.md` e `deployment/README.md`. Após autorização de transferência, usar o perfil privado do servidor dedicado e a opção `--stage-bingx`. Conferir o hash remoto. A instalação exige janela e autorização próprias. Preservar a guarda de histórico e cadastro BingX, os pools IIS, as proteções e a fila de alertas. Conferir o limite de núcleos e a afinidade do Factory.
4. Em ambiente de teste, confirmar licença, importação QuantInsight, prova nativa do motor, autenticação e escopo MCP e prévia sem despacho nos modos codex e host. Verificar os serviços, `/healthz`, `/api/windows`, IDs e heartbeat. O esquema de ROI é aditivo. Checar tabelas, política autorizada, versão do worker e compatibilidade de recibos antigos antes de admitir qualquer nova entrada. Começar em simulação. Conferir no ambiente aprovado os parâmetros específicos de cada conta, inclusive One-way, lado, multiplicador, preço, ID do gatilho e eventual ordem derivada.
5. Conciliar posições, proteções e reduções com os registros da corretora. Confirmar cada estado incerto por identidade e quantidade. Verificar a cada ciclo as saídas vencidas, alvos aceitos sem confirmação, saldos residuais e cancelamentos externos. Revisar diariamente cobertura, custos, atrasos de gatilho, divergências de ROI e resultados por revisão. Não rearmar alvos alterados pelo operador. A liberação de uma nova política Live requer revisão e autorização separadas.

## Reversão

Se houver divergência, interromper novas admissões pelo controle autorizado e manter um único responsável pelas proteções e reduções. Preservar as evidências, identificar a primeira divergência e conciliar ordens incertas antes de tentar uma troca. Uma versão antiga pode desconhecer alvos nativos abertos ou posições sem prazo. Não reverter enquanto ela não puder assumir com segurança a gestão, ou até que as responsabilidades estejam resolvidas em manutenção supervisionada. Usar `--rollback` apenas com par compatível, guarda satisfeita e autorização. Preservar ProgramData, releases referenciadas, ledger, WAL, tabelas ROI, configurações e credenciais. Revalidar saúde, heartbeat, posição, ordem, proteção e histórico de cada conta. Em desenvolvimento, retirar apenas os trechos deste lote em Syfra e zustmme juntos, conservando outras alterações locais e o estado.
