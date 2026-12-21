# zustmme

Dashboard local para acompanhar, na mesma tela, a pesquisa do AlgoMaker com QuantInsight e a carteira em paper na Bybit Linear USDT. O painel lê o estado do Factory e do executor. Os serviços consultam dados públicos e as execuções são simuladas.

## Executar

No Linux com systemd de usuário, abra a mesa `/#research` do Syfra e use a janela **Actions**. O comando **Start Factory + paper** inicia um supervisor e dois serviços independentes na sessão do usuário. O executor mantém a carteira compartilhada e o Factory dispõe de três processos de pesquisa com prioridade menor. O supervisor respeita a intenção gravada ao reiniciar. `./ops/start.sh` retoma essa intenção em uma nova sessão. O dashboard Python pode ser iniciado separadamente pela linha de comando.

A raiz padrão é `.state/`. A configuração `ZUSTMME_STATE_DIR` seleciona outra instalação e gera nomes de unidades exclusivos por raiz. O runtime usa AlgoMaker 0.0.219, QuantInsight e as dependências Python 3.11 do Omex. Configure `ALGOMAKER_PYTHON`, `QUANTINSIGHT_ROOT` e `QI_EXTRA_PACKAGES` para outra instalação. Na raiz padrão, consulte `systemctl --user status zustmme-{control,factory,monitor}` e `journalctl --user -u zustmme-monitor`.

A pausa bloqueia a admissão de contratos e de novas posições. Os resultados já em curso, as saídas, a marcação a mercado e o funding continuam. Cada comando tem revisão e recibo duráveis em `control.sqlite3`. O executor é o único escritor de `monitor/paper.sqlite3`. A retomada exige um fechamento posterior à solicitação. A opção de novo período captura o catálogo contemporâneo e pesquisa os últimos 30 dias UTC completos. O catálogo e os dados de cada novo período ficam arquivados por data e campanha. Os arquivos e posições de campanhas anteriores permanecem disponíveis.

## Pesquisa e monitor

Cada teste independente começa com 1.000 USDT. O universo é a captura datada dos perpétuos cripto lineares liquidados em USDT da Bybit. O histórico é reconciliado e a coorte reflete os contratos disponíveis na data da captura. A única condição de entrada é o Liquidity Sweep de 15 minutos da QuantInsight. Todos os contratos, inclusive BTCUSDT e ETHUSDT, usam zonas dos pivôs confirmados do próprio preço negociado (LAST). A fonte aparece como **Pivôs de preço** nas estratégias do Factory e nos recibos do Monitor.

Em cada lado, a regra prioriza a zona com mais pivôs confirmados sobrepostos. Em caso de empate, escolhe a zona mais próxima da abertura do candle. A contagem expressa confluência de preços. O volume monetário de liquidações nesses níveis é desconhecido.

O sinal de compra requer que o pavio atravesse a zona inferior e o corpo da barra feche acima dela. Para a venda, o pavio atravessa a zona superior e o corpo fecha abaixo. A seleção da zona usa somente evidência disponível na abertura. O primeiro fechamento elegível é o seguinte à inscrição da estratégia no Monitor. Durante a espera, o Monitor coleta os candles LAST e prepara os pivôs. A decisão tem prazo de 30 segundos após o fechamento e é compartilhada pelas variantes elegíveis que diferem apenas na saída. Quando uma zona muda durante a barra e a ordem da interação fica ambígua, o recibo identifica essa causa. Uma posição aberta mantém a regra de saída e os lançamentos de funding da entrada original.

Duas variantes mantêm a posição por 8 ou 16 barras. A pesquisa usa as regras da QuantInsight e o avaliador nativo do AlgoMaker. O tamanho de referência por entrada é 250 USDT, com custos simulados de 5,5 pontos-base de taxa e 2 pontos-base de slippage por execução.

Esta campanha usa os últimos 30 dias UTC completos da captura, com quatro dias adicionais de aquecimento. A primeira rodada avalia de 28/10/2026 a 26/11/2026, inclusive. A curva do teste usa o MARK no fechamento de cada barra de 15m. O teste fora da amostra usa as variantes fixadas antes da avaliação. O filtro requer PF líquido estritamente superior a 1,20 e drawdown máximo de até 20% na curva marcada a mercado. O Factory diferencia reprovação, dados insuficientes e falha técnica. A carteira paper compartilha um único capital de 1.000 USDT entre as estratégias aprovadas. Os cartões de resultados e o histórico refletem os arquivos dos serviços; o monitor pode ficar aguardando enquanto a pesquisa avança.

Um resultado **Indisponível** indica que o teste não pôde ser classificado, por exemplo porque não houve operações encerradas, perda para calcular um PF finito ou dados de preço/funding suficientes para validar a curva. **Reprovada** indica que a medição foi possível e algum limite foi descumprido. O Monitor informa separadamente quando um sinal carece de dados observados a tempo.

## Licença

O código original do zustmme está sob a [licença MIT](LICENSE). Copyright (c) 2026 SPECTRALNULL.

Veja os [avisos de redistribuição](NOTICE.md) sobre as integrações com QuantInsight Lite e AlgoMaker.
