# MyTranslator para ReShade

Esta extensão permite traduzir um jogo em tela cheia exclusiva quando o Windows impede a captura normal. Ela trabalha com o modo Gaming desta versão do MyTranslator. O OCR e a tradução continuam no aplicativo local.

## Compatibilidade

- APIs suportadas incluem Direct3D 9, 11 e 12, Vulkan e OpenGL. Os testes usam aplicativos próprios de 32 e 64 bits a 1920 × 1080 com ReShade 6.8.0. A extensão não foi testada em jogos comerciais.
- Em Direct3D 12 e Vulkan, a extensão aguarda a GPU antes de substituir uma textura em uso. Em cenas com muitas alterações, isso pode causar pequenas pausas. No OpenGL, a captura requer um contexto com buffer duplo e suporte a objetos de framebuffer.
- Use somente em jogos que permitam o ReShade com extensões. Evite jogos competitivos, serviços com antitrapaça e títulos que proíbam modificações. Não desabilite proteções. A edição do ReShade com suporte completo a extensões é distribuída sem assinatura.
- Requer saída SDR de 8 bits por canal, até 8.294.400 pixels, com no máximo 4096 pixels por eixo. A resolução da imagem deve coincidir com a área da janela em pixels físicos. HDR não é suportado.

## Como usar

1. Confira se o jogo permite extensões. Com o jogo fechado, use o [instalador oficial do ReShade](https://reshade.me/) com **full add-on support** para o executável e a API gráfica do jogo. Não é preciso instalar efeitos. Se o jogo já usa o ReShade, confira a edição e a versão antes de fazer mudanças.
2. Copie apenas **MyTranslator.addon64** para um jogo de 64 bits ou **MyTranslator.addon32** para um jogo de 32 bits. Use a pasta de extensões configurada no ReShade, normalmente a pasta do executável junto à biblioteca do ReShade. A arquitetura é a do jogo. O pacote não inclui o ReShade.
3. Abra o jogo e confirme que **MyTranslator** aparece na guia **Add-ons** do ReShade. Abra o MyTranslator, entre em **Gaming** e selecione a **janela do jogo**. A seleção de monitor usa a captura normal do Windows.
4. Escolha o idioma, a área e o fundo. Clique em **Ligar tradução** e volte ao jogo. Mantenha a tela cheia exclusiva. O aplicativo procura a extensão quando a janela ocupa o monitor inteiro ou a captura do Windows está bloqueada. A indicação **ReShade ativo** aparece quando chegam imagens. O carregamento inicial do modelo pode demorar.
5. Com **Desfocado**, a tradução recebe contorno nas letras e mantém as cores da cena. **Escuro sólido** mantém a caixa escura. O efeito é aplicado pelo aplicativo MyTranslator. Atualize também o aplicativo ao trocar a extensão.
6. Para parar, use **Desligar tradução** ou **Ctrl+Alt+F8** quando disponível. Para remover a extensão, feche o jogo e retire o arquivo MyTranslator.addon32 ou MyTranslator.addon64 da pasta de extensões.

Se a leitura ficar pausada, confira a janela, a versão do ReShade, a arquitetura do jogo e a resolução. Quando a extensão fica dois segundos sem enviar imagens e o driver permite a captura normal, o aplicativo volta à sobreposição externa. Para tentar novamente, tire o foco do jogo e volte a ele.

## Funcionamento e privacidade

O MyTranslator pede até quatro quadros por segundo. A extensão lê a imagem antes de desenhar a tradução. No modo de diálogos, apenas os 40% inferiores são enviados ao aplicativo. A leitura do quadro completo na GPU pode afetar a fluidez. A comunicação usa memória compartilhada local por processo e janela. A extensão não grava imagens em disco e interrompe o desenho ao perder o foco ou deixar de receber sinais do aplicativo.

## Compilação

Na raiz do repositório, com o Visual Studio e as ferramentas C++ para Windows instaladas, execute `./reshade/build.ps1` no PowerShell. O script baixa os cabeçalhos do SDK ReShade 6.8.0 e ImGui 1.92.5 para a pasta de compilação em `.venv` e produz os dois arquivos em `reshade/bin`. O script não instala extensões em jogos.
