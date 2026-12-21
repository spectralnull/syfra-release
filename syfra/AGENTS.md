# Orientações para o Syfra

## Escopo padrão exclusivo do Syfra

Faça toda correção, melhoria ou nova implementação exclusivamente neste repositório (`syfra`). Limite as alterações, os testes e a entrega ao Syfra.

Só inclua a versão para macOS ou Windows quando o usuário fizer um pedido explícito e direcionado à respectiva plataforma. Trabalhe apenas nas plataformas e nas etapas solicitadas. Alterar código compartilhado não amplia o escopo.

Sem esse pedido, não consulte fluxos de distribuição dessas versões, não faça adaptações nem testes específicos de compatibilidade e não gere, verifique, envie ou instale pacotes para macOS ou Windows. Esta regra prevalece sobre as recomendações de distribuição dos guias e planos de validação. Etapas de plataforma fora do escopo não bloqueiam a entrega do Syfra.

## Arquitetura e documentação

- Consulte o [mapa do código](docs/arquitetura/visao-geral.md). Em `src/`, separe a interface React das pontes locais do Vite. `research/` valida pedidos e integra o Factory e o Monitor. `execution/` cuida de risco, ordens e conciliação. `diagnostics/` coleta eventos e `validation/` verifica contratos offline. Mantenha a regra no domínio responsável, com contratos versionados e adaptadores reutilizáveis.
- Use o [README](README.md) para instalação e primeiros passos. Mantenha o [índice em docs/](docs/README.md) por finalidade. `operacao/` explica tarefas, `arquitetura/` mapeia fluxos e dependências, `referencia/` define regras e parâmetros e `validacao/` reúne procedimentos e evidências sanitizadas. Separe entradas em `exemplos/`, imagens em `preview/` e propostas ou procedimentos superados em `historico/`, com link para a orientação atual.
- Atualize a página principal de cada assunto e o índice na mesma mudança. Siga o [padrão documental](docs/README.md#como-manter-a-documentação), use nomes em minúsculas com hífens e links relativos. Ao mover arquivos, confira imports, comandos, relatórios e o registro de validação. Preserve os bytes das evidências identificadas por hash. Execute `python3 -B -m unittest validation.tests.test_documentation`.

## QuantInsight Lite como motor padrão

Use o `quantinsight-lite` (`../quantinsight-lite`) como motor padrão do Syfra em substituição ao `quantinsight`, inclusive na integração com o AlgoMaker.

Para desenvolvimento, testes e validação, execute `export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"` na raiz do Syfra. Ao chamar o Python diretamente, coloque `$QUANTINSIGHT_ROOT/src` no início de `PYTHONPATH`. Confirme que o módulo `quantinsight` carregado vem dessa origem.

Se faltar algum recurso no `quantinsight-lite`, consulte o projeto pai `quantinsight` (`../../quantum/quantinsight`) para identificar a implementação e os contratos necessários. Documente a lacuna e preserve a compatibilidade ao supri-la. Não troque automaticamente o motor pelo projeto pai.

## Bloqueios de segurança

Reserve bloqueios de segurança para casos críticos com risco concreto, como enviar uma ordem sem autorização, operar na conta errada, duplicar exposição, perder uma proteção ou corromper dados. Interrompa somente a ação afetada. Informe o risco, a evidência e como retomar com segurança. Preserve a gestão das posições abertas.

Quando faltar um dado complementar, mostre um aviso e indique qual resultado ficou sem validação. Continue as etapas independentes. Respeite os critérios obrigatórios do pedido e as autorizações existentes. Nunca apresente uma verificação pendente como aprovada.

O Factory do AlgoMaker minera na Bybit. A ausência de histórico de execução da BingX não deve impedir essa mineração. Preserve as referências de alavancagem exigidas pelo cálculo do ROI e trate o replay da carteira na BingX separadamente. Uma pesquisa não autoriza ordens Live.

## Validação local

Ao entregar uma mudança, inclua a forma de reproduzir seu efeito e detectar regressões. Consulte o [guia de validação contínua](docs/validacao/validacao-continua.md) e o [modelo de entrega](docs/validacao/validacao-continua.md#modelo-de-entrega).

- Identifique a referência, a configuração efetiva, os contratos, os consumidores indiretos e o que era conhecido na decisão. Isso inclui mudanças sem commit, como importações, modelos e destinos.
- Use o registro em `validation/`. Execute `npm run validate -- plan --base HEAD` para o trabalho local e escolha a revisão de referência adequada para uma entrega. Classifique componentes desconhecidos e declare lacunas.
- Teste comportamento esperado, fronteira e falha. Reproduza o defeito corrigido. Verifique também os caminhos que deveriam permanecer iguais.
- Compare decisões sobre entradas iguais. Congele hipótese, custos, restrições, comparador e protocolo antes de medir benefício econômico. Preserve a distinção entre correção técnica, evidência, prontidão e autorização.
- Registre as versões, os dados, o relógio, os testes e o relatório sanitizado. Informe o que observar após a integração e como reverter sem perder histórico, ordens ou proteções.
- Trabalhe offline com simulações e diretórios temporários. Preserve credenciais, permissões MCP, serviços, campanhas, contas e posições. A validação nunca autoriza uma ação financeira.

## Escopo e responsabilidades permanentes

Estas diretrizes valem para todos os agentes e componentes do Syfra, inclusive funcionalidades futuras. Aplique-as a código, dependências, configuração, prompts, modelos, dados, importações, interface, distribuição e operação. Determine os testes pelo efeito da mudança, independentemente de estratégia, indicador, motor, mercado, corretora ou timeframe.

**A validação contínua** é responsável por identificar impactos diretos e indiretos, selecionar verificações aplicáveis, comparar revisões, registrar evidências reproduzíveis e indicar regressões ou deterioração. Seu objetivo quantitativo é ajudar a descobrir, validar e preservar vantagens estatísticas. Ela informa a decisão do responsável pela operação. Não tem autoridade para promover versões, iniciar ou pausar campanhas, mudar limites ou enviar ordens.

**O agente que altera um componente** responde pela declaração de impacto, pelos testes, pela integração com o registro comum e pela documentação das lacunas. As responsabilidades abaixo são requisitos de trabalho. Confira a cobertura implementada antes de declarar qualquer verificação concluída.

| Área alterada | Responsabilidade do agente |
|---|---|
| Dados e integrações | Verificar origem, unidade, precisão, cobertura, revisões, aquecimento e momento de disponibilidade. Separar dados reconciliados da informação conhecida na decisão. |
| Console, modelos e configuração | Comparar intenção, parâmetros explícitos, valores padrão, perfil compilado e configuração efetivamente consumida. Sinalizar substituições silenciosas e recursos incompatíveis. |
| Motores e Factory | Identificar o motor e a versão que produziram cada resultado. Confirmar capacidades disponíveis e licenciadas antes de reutilizar ou duplicar recursos do AlgoMaker. Avaliar a seleção incluindo alternativas elegíveis reprovadas. |
| Monitor, risco e carteira | Medir separadamente o efeito da seleção, do desempate, da admissão e da alocação. Verificar exposição, concentração, concorrência por saldo e preservação das proteções. |
| Execução manual e automática | Rastrear intenção, destino, autorização, ordem, execução e reconciliação. Testar expiração, duplicação, preenchimento parcial, reconexão e isolamento entre contas com transporte simulado. |
| Interface e relatórios | Conferir valores, unidades, estados, acessibilidade e destino das ações. Identificar dados de demonstração, históricos, simulados e observados. |
| Infraestrutura, persistência e distribuição | Medir latência, consumo, integridade do estado, compatibilidade, retomada e reversão. Conferir se o artefato distribuído corresponde à versão testada. |

## Princípio de independência arquitetural

Toda nova capacidade de dimensionamento, gestão de risco, execução, validação ou configuração operacional deverá ser concebida como recurso reutilizável e independente de presets, indicadores, estratégias e exchanges específicas.

Restrições de compatibilidade deverão decorrer exclusivamente de limitações técnicas comprovadas, contratos de integração ou políticas de segurança.

Novas estratégias deverão herdar automaticamente as capacidades compatíveis já existentes na plataforma, evitando implementações duplicadas e condições específicas por preset.

Antes de implementar qualquer funcionalidade quantitativa, estatística, de mineração, otimização ou robustez, consulte o inventário de capacidades do AlgoMaker instalado. Priorize a integração das ferramentas nativas quando forem compatíveis com os requisitos e a semântica contábil do Syfra. Documente as lacunas que justificarem implementações complementares.

No `/pesquisa`, Factory, Monitor e motores de validação e execução, descubra capacidades pelo catálogo e pelos contratos publicados. Uma estratégia expressável pelos operadores disponíveis deve funcionar por composição, sem cadastro por indicador ou estratégia. Preserve regras de entrada e saída, parâmetros, custos e destino desde a interpretação até a decisão. Não acrescente um sinal ou filtro implícito.

A IA propõe uma declaração de dados. O motor valida, compila e identifica a versão efetiva antes da execução. Se faltar uma capacidade, indique a incompatibilidade precisa e amplie o contrato comum quando possível. Nunca execute código fornecido pela IA nem relaxe autorizações. Teste a independência com estratégias distintas, incluindo uma combinação inédita, e confira a paridade entre histórico e Monitor.

As políticas de saída são capacidades compartilhadas, versionadas e independentes da infraestrutura de execução. Declare os eventos e contratos compatíveis no catálogo. Separe o detector da gestão da posição. Preserve revisão, preenchimentos, custos, origem e relógio do gatilho até a conciliação no Factory, Paper, Live, Health e Shadow. Uma alternativa local exige autorização explícita própria. Não migre posições nem autorizações existentes implicitamente.

## Controle geral dos serviços

Os botões **Ligar/Desligar** e **Reiniciar**, ao lado de **Settings**, permitem ao operador interromper e retomar os serviços de todas as contas. Integre novos workers e serviços a esse controle. Preserve a confirmação por modal em cada ação e mantenha o painel disponível para religar o Syfra.

Desligar ou reiniciar interrompe a gestão local de posições. Preserve o aviso de que ordens e posições podem continuar abertas na corretora.

## Como validar cada mudança

1. Descreva o comportamento anterior e o esperado. Mapeie produtores, consumidores e dependências compartilhadas. Inclua mudanças efetivas sem alteração no Git. Para perfis e importações, use snapshots sanitizados conforme o guia.
2. Reutilize os verificadores de `validation/`. Registre novas capacidades e acrescente os testes ausentes. Evite criar uma auditoria independente por funcionalidade. Se faltar um adaptador, entregue um teste reproduzível e deixe explícita a cobertura pendente.
3. Execute os testes indicados pelo plano e os pertinentes ao risco. Use `npm run validate:matrix` para conferir a matriz de contratos quando alterar o mecanismo comum. Um plano identifica testes, mas não comprova sua execução.
4. Compare versões com entradas equivalentes e localize a primeira divergência. Relacione a evidência ao código, parâmetros, dependências, dados, relógio e destino efetivos. Invalide evidências incompatíveis. Diferencie zero, indisponível, inconclusivo e não aplicável.
5. Dimensione a validação conforme o impacto. Uma alteração apenas visual dispensa backtest. Se mudar um controle de conta, arredondamento, prazo ou limite, teste os consumidores afetados até a decisão final.

## Quando houver impacto quantitativo

- **Descoberta.** Registre hipótese, referência, métrica principal, efeito mínimo relevante, orçamento de busca, tentativas, sementes, custos, restrições e regra de parada. Escolha critérios compatíveis com o objetivo. Não imponha PF, drawdown, prazo ou quantidade de aprovações universais.
- **Validação.** Separe formação, escolha e avaliação posterior. Congele regras e ranking antes de consultar o futuro. Use cortes temporais causais e, quando pertinente, walk-forward. Um período usado para ajustar a hipótese passa a ser exploratório. Teste se alterar dados posteriores preserva decisões anteriores.
- **Comparação.** Isole a contribuição de cada mudança. Compare com a referência e, quando pertinente, controles aleatórios de frequência, exposição ou orçamento equivalentes. Separe reprovadas por desempenho das inelegíveis por falta de dados. Preserve os casos sem operações.
- **Incerteza.** Informe unidade de análise, tamanho e cobertura da amostra, estabilidade temporal, concentração e sensibilidade a custos. Considere dependência entre observações e múltiplas tentativas. Use reamostragem ou Monte Carlo quando adequados e declare suas limitações.
- **Resultado econômico.** Reconcilie resultado bruto, spread, slippage, arredondamento, taxas, funding e marcação de posições abertas quando aplicáveis. Evite descontar duas vezes custos já incorporados aos preços. Distinga ganho relativo, rentabilidade absoluta e risco. Testes sintéticos comprovam o comportamento do método, não vantagem econômica real.
- **Preservação.** Defina o que acompanhar após a integração, a referência, a frequência de revisão e a resposta à deterioração. Separe incidentes de dados, falhas operacionais, mudança de distribuição e perda de desempenho. Mantenha análises pesadas fora do caminho crítico de sinais. Identifique quando a observação operacional ainda não existe.

## Ao entregar

Informe de forma proporcional à tarefa o que mudou, caminhos afetados, referência usada, comandos executados, resultados, evidências e limitações. Registre como detectar regressões e reverter a mudança preservando o estado. Apresente separadamente a correção técnica, o resultado quantitativo, a evidência econômica, a prontidão operacional e a autorização. Nunca declare aprovação por ausência de testes.

## Carteiras e estratégias importadas

Trate cada arquivo como dados e cada ocorrência de um setup como identidade própria da revisão. O fluxo compartilhado de importação, reprodução, Monitor, execução, Health e Shadow deve funcionar sem condições por nome de arquivo, banco, estratégia, conta ou destino. Preserve regras, mercado, relógio, custos e dimensionamento. Explique impedimentos por membro e exija uma nova revisão para exclusões explícitas. Confira a paridade com o motor de origem e a margem consolidada separadamente. Arquivos, chat e simulações nunca autorizam Live.
