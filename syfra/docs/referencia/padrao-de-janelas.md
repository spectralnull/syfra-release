# Sugestão de padrão para as janelas do Syfra

[Documentação › Referência](../README.md#referência) · [Workspaces e comandos](../operacao/terminal.md#workspaces-e-comandos)

A proposta é manter a identidade da ferramenta à esquerda e as ações da janela sempre na mesma ordem à direita. A engrenagem abre as opções da própria janela sem tirar o usuário da mesa.

As duas capturas preservam detalhes da antiga janela de CVD. O símbolo e o grupo ilustram o desenho anterior, com dados de demonstração. Market e Macro agora exibem apenas **Workspace**.

## Barra de título

![Barra original com ícone, título e contexto à esquerda. À direita ficam o grupo, a engrenagem, destacar, focar e fechar.](../preview/janela-cabecalho.png)

À esquerda, use um ícone pequeno, o nome da ferramenta em destaque e, quando útil, um contexto curto e discreto após `::`. O espaço flexível entre título e ações serve para arrastar a janela. Um clique duplo nessa área alterna entre foco e restauração. Cliques nos botões ficam fora das duas ações.

| Ordem à direita | Controle | Comportamento sugerido |
| --- | --- | --- |
| 1 | Vínculo `[A]` ou `PIN` | Mostrar apenas quando houver contexto compartilhado. Um clique alterna entre acompanhar o grupo e manter a seleção local. |
| 2 | Engrenagem | Após um divisor vertical, abrir ou fechar as configurações locais. Manter o botão destacado enquanto o painel estiver aberto. |
| 3 | Retângulos sobrepostos ou grade | Destacar a janela ou encaixá-la novamente. O ícone indica a ação disponível. |
| 4 | Expandir ou restaurar | Focar a janela ou recuperar a disposição anterior. |
| 5 | Fechar | Retirar a janela da mesa. Preservar suas preferências e manter os serviços em execução. |

Reserve uma posição só para ações disponíveis. Uma janela sem vínculo pode começar pela engrenagem. Se ela também não tiver configurações próprias, o primeiro botão será o de destacar.

## Configurações pela engrenagem

![Painel da engrenagem com vínculo ao grupo, seletor de símbolo e setas para trocar a posição da janela.](../preview/janela-configuracao.png)

Abra um painel compacto logo abaixo da engrenagem, alinhado à direita e contido na janela. Organize as opções pela sequência de uso.

1. **Definir o alcance.** Quando houver vínculo, exiba a opção de acompanhar o grupo. Identifique no seletor se uma mudança vale para o grupo ou só para esta janela. Mantenha essa escolha em sincronia com o botão da barra.
2. **Escolher o valor.** Alinhe o rótulo à esquerda e o seletor à direita. Mostre a seleção atual ao abrir. Reserve o painel para preferências de visualização da ferramenta. A conta, o destino e os serviços continuam nos controles globais.
3. **Ajustar a posição.** Após um divisor, use setas para mover a janela entre posições do mosaico. Mostre-as quando houver pelo menos duas janelas encaixadas e a janela atual estiver encaixada e fora do foco exclusivo.

Feche o painel com a engrenagem, um clique fora ou `Esc`. Com `Esc`, devolva o foco à engrenagem. Cada controle deve ter nome acessível com a ação e o nome da janela, foco visível e estado anunciado por `aria-expanded` ou `aria-pressed`, conforme a função.

## Medidas da referência

| Elemento | Referência visual |
| --- | --- |
| Moldura | Borda de 1 px em `#30363b`, ativa em `#b97645`. Corpo em `#101419` e sombra na janela flutuante. |
| Barra | Altura de 35 px, margens internas de 13 px à esquerda e 10 px à direita, intervalo de 9 px. Fundo `#171b20`, ativo `#1d1c1b`. |
| Texto e botões | Título de 13 px com peso 600, contexto de 11 px. Ícones de 13 px, botões de 22 × 23 px e intervalos de 2 px na captura. Ampliar a área de toque quando necessário. |
| Painel | Até 230 px de largura, recuo lateral de 5 px e preenchimento de 14 px. Limitar a altura à janela e permitir rolagem interna. |

Em janelas estreitas, preserve a ordem das ações. A referência compacta os intervalos até 467 px de largura e oculta o contexto secundário até 355 px. Confira a largura da própria janela, inclusive quando estiver flutuando.

Para avaliar uma futura adoção, comece pela [moldura compartilhada](../../src/workspace/WindowShell.tsx) e pelos [estilos das janelas](../../src/workspace/windows.css). Verifique se é possível configurar uma janela, movê-la, focá-la e voltar à disposição anterior pelo teclado e pelo ponteiro. A proposta não altera os controles das janelas existentes.
