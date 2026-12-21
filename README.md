# MyTranslator

Traduz aulas, quadrinhos e livros para outro idioma. Use a barra superior para alternar entre as telas ou voltar ao **Início**.

- **Traduzir vídeos**: arquivos e links viram vídeos com legenda e voz dublada.
- **Traduzir ao vivo**: legenda na hora o som de um programa, para aulas que não dá para baixar.
- **Gaming** traduz os textos visíveis de uma janela ou monitor e mostra a tradução sobre o jogo.
- **Traduzir imagens**: tirinhas, quadrinhos e mangá com a tradução escrita dentro dos balões.
- **Traduzir documentos**: livros e textos em PDF, EPUB, Word ou .txt, devolvidos no mesmo formato.

Em **Minhas traduções**, os trabalhos em andamento aparecem primeiro. Os demais ficam em ordem de envio, do mais recente ao mais antigo. Busque pelo nome, playlist, tipo ou idioma, com ou sem acentos. Use o filtro para ver tarefas em andamento, concluídas ou com erro. Selecione uma linha para abrir o vídeo, ver a imagem ou localizar o arquivo e suas ações.

O botão de lua ou sol alterna entre os temas claro e escuro. A preferência fica salva no navegador.

## Usar

1. Deixe o Ollama aberto e dê dois cliques em `MyTranslator.bat`.
2. Em **Traduzir vídeos**, clique em **Nova playlist** (ou **Traduzir vídeos** para vídeos avulsos), escolha idioma e voz e monte a lista: cole links (de vídeos ou de uma playlist do YouTube) e arraste arquivos. Eles são traduzidos e aparecem na ordem da lista.
   Em **Editar playlist**, na lista lateral, você renomeia a playlist e os vídeos, muda a ordem, move vídeos entre playlists, adiciona mais vídeos ou exclui a playlist.
3. Quando terminar, assista ali mesmo, alternando voz e legenda, ou baixe o MP4 dublado e a legenda SRT. Cada aula continua de onde você parou. Na tela do vídeo, **Renomear ou mover** troca o nome ou a playlist, e **Excluir vídeo** apaga a tradução. Clique com o botão direito em um vídeo ou playlist da lista lateral para ver os atalhos: mover para outra playlist com um clique, renomear, mudar a ordem, baixar e excluir. No teclado, F2 renomeia o vídeo ou a playlist em foco, e Alt+↑ e Alt+↓ mudam a ordem.

Ao reabrir o programa, a fila retoma as tarefas pendentes. Durante a tradução de um vídeo, o programa salva o texto a cada 10 frases e ao concluir a etapa. Se houver uma interrupção, ele pode precisar traduzir novamente até 9 frases.

Se uma tarefa não puder ser carregada, a tela inicial mostra as pastas afetadas. As demais tarefas continuam disponíveis. O programa preserva as pastas sem `job.json` ou com dados inválidos em `videos/`, inclusive envios interrompidos. Confira o conteúdo antes de remover sobras manualmente.

## Dublagem e sincronização

- O programa aproveita até 140 ms de folga antes e depois de cada fala para evitar acelerações desnecessárias. Quando há espaço, reserva 65 ms entre frases. Se o trecho ainda não couber, a voz pode acelerar até 1,35×. Em passagens muito densas, a fala pode terminar depois da imagem para preservar as últimas palavras.
- O volume da voz é equilibrado por frase, com transições curtas nas pontas. O áudio original fica baixo durante a narração e volta ao volume normal nas pausas mais longas.
- Em vídeos novos, a legenda traduzida acompanha a voz selecionada. **Baixar legenda (SRT)** usa os tempos da dublagem ou do áudio original, conforme essa escolha. O MP4 dublado inclui a legenda sincronizada com a narração. Vídeos já concluídos mantêm a legenda existente.

## Traduzir ao vivo

Para aulas que não dá para baixar, como os cursos da Udemy, assista no próprio site e deixe o MyTranslator legendar o som:

1. Em **Traduzir ao vivo**, escolha o programa que vai tocar a aula (por exemplo, o navegador), o idioma, e clique em **Ligar legenda**.
   A lista mostra os programas com som aberto. Todas as abas de um navegador contam como um programa só. **Todo o som do computador** ouve tudo o que sai no alto-falante.
2. Uma janela pequena abre na frente de tudo. Arraste-a para onde quiser, por exemplo embaixo do vídeo.
3. Dê play na aula. Cada fala aparece traduzida alguns segundos depois. A lista completa fica na tela do MyTranslator.

- O programa só escuta o som, como a Legenda ao Vivo do Windows. Nada é baixado nem gravado: o áudio e o texto ficam na memória e somem ao fechar o programa.
- Escolher um programa deixa de fora o som dos outros, como música ou chamadas. Isso precisa do Windows 11.
- Se a legenda parar ao trocar de fone ou alto-falante, ligue de novo.
- A legenda ao vivo e a tradução de vídeos dividem a placa de vídeo. Com a legenda ligada, os vídeos esperam na fila. Com um vídeo sendo traduzido, a legenda espera ele terminar.

## Modo Gaming

1. Abra o jogo e o Ollama. Use o jogo em janela ou tela cheia sem bordas.
2. Em **Gaming**, selecione a janela do jogo ou um monitor. Se o jogo foi aberto depois, use **Atualizar janelas**.
3. Para menus, escolha **Toda a área selecionada**. Para jogos com legendas na parte de baixo, **Diálogos nos 40% inferiores** reduz a área processada e evita ler o restante da interface.
4. Escolha o idioma e o **Fundo da tradução**. O padrão **Desfocado** suaviza a cena sem escurecê-la e aplica um contorno fino às letras. Use **Escuro sólido** para obter mais contraste. Clique em **Ligar tradução** e volte ao jogo. O primeiro carregamento do modelo pode levar alguns segundos. A tradução aparece sobre o texto original, sem interceptar cliques.
5. Para encerrar, use **Ctrl+Alt+F8** quando o atalho estiver indicado na tela ou **Desligar tradução**. Fechar apenas a interface do navegador não encerra o servidor. A sobreposição some ao desligar, mas a fila pode esperar a operação atual do modelo terminar.

O modo janela lê a área visível do jogo em primeiro plano. A sobreposição acompanha a janela e some ao minimizar ou trocar de aplicativo. No modo monitor, a captura continua ao mudar de aplicativo. Outros conteúdos visíveis na região selecionada, inclusive notificações sobre o jogo, podem ser lidos. As imagens ficam na memória do processo. O RapidOCR reconhece o texto e o Ollama local recebe os trechos para tradução. O programa não cria gravações nem adiciona as falas à biblioteca.

O OCR continua lendo enquanto o modelo traduz. O Gaming prioriza falas, usa até três falas anteriores como contexto e substitui leituras pendentes pela mais nova. Instruções como “Click to skip” e grupos de comandos comuns de menu em inglês têm tradução direta para português. Para reduzir a espera em jogos com legendas na parte de baixo, escolha **Diálogos nos 40% inferiores**.

Ao abrir o painel Gaming, o programa prepara os modelos locais antes de começar a captura. Para português há duas opções em **Tradução**.

- **Automática com revisão do Gemma** mantém a tradução contextual. Quando identifica inglês, mostra prévias em lote enquanto o Gemma revisa. O texto pode mudar durante a revisão.
- **Rápida · inglês → português · CPU** usa apenas o modelo bilíngue local para traduzir, sem carregar o Ollama. É útil para menus e jogos que ocupam a GPU. Pode produzir português europeu, interpretar nomes literalmente ou perder nuances de uma fala. Para jogos em outros idiomas, use a opção automática.

Na área de diálogos, o Gaming aguarda a repetição do texto ou a pontuação final para evitar traduzir cada trecho enquanto as letras aparecem. Isso pode acrescentar uma leitura a falas sem pontuação.

No modo rápido com **Diálogos nos 40% inferiores**, o Gaming compara até três leituras anteriores para recuperar espaços e letras repetidas. Algumas expressões são adaptadas ao português brasileiro. Se o jogo avançar cedo, até dois trechos podem continuar acima da nova fala com a indicação **Anterior**. Cada trecho tem seu próprio tempo de leitura, estimado em 16 caracteres por segundo mais 0,9 segundo para mudar o olhar, com uma meta de 2,5 a 12 segundos no total. A faixa cede espaço a outras traduções. O jogo continua no ritmo normal.

O iniciador baixa o [modelo inglês–português 1.9 do Argos](https://argos-net.com/v1/translate-en_pt-1_9.argosmodel) ao atualizar as dependências e verifica sua integridade. Se o download falhar, o Gemma continua disponível. Para repetir a instalação, execute `.venv\Scripts\python gaming_fast.py` na pasta do projeto. O modelo original é [OPUS-MT](https://aclanthology.org/2020.eamt-1.61/), de Jörg Tiedemann e Santhosh Thottingal, licenciado sob [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

Se uma fala desaparecer durante a tradução, abra **Últimas falas traduzidas** no painel Gaming. As seis traduções mais recentes ficam em memória até desligar o modo, inclusive quando chegam tarde demais para exibição sobre o original. Frases muito rápidas podem passar sem reconhecimento. A velocidade depende do hardware, da quantidade de texto e do carregamento do modelo. A tradução de tela compartilha a GPU com a fila e a legenda ao vivo.

O recurso usa a área de trabalho do Windows e uma janela transparente externa. Requer Windows 10 atualizado ou Windows 11. Em tela cheia exclusiva, em conteúdo com captura restrita ou quando outro programa impede sobreposições, a imagem pode ficar preta ou a tradução pode não aparecer.

**Tela cheia exclusiva.** A [extensão opcional MyTranslator para ReShade](reshade/README.md) atende Direct3D 9, 11 e 12, Vulkan e OpenGL em jogos compatíveis que autorizam extensões. Selecione a **janela** do jogo. O Gaming procura a extensão quando a janela ocupa o monitor inteiro ou o Windows bloqueia a captura. A indicação **ReShade ativo** aparece ao receber imagens. Se nenhuma das duas formas de captura estiver disponível, a leitura pausa até a imagem voltar.

## Traduzir imagens

Para uma tirinha da internet, um quadrinho ou um mangá:

1. Em **Traduzir imagens**, escolha o idioma e envie as páginas: arraste, clique em **Escolher arquivos**, ou copie uma imagem de um site e cole com Ctrl+V.
   Imagens enviadas juntas viram um capítulo, na ordem dos nomes (`pagina 2` vem antes de `pagina 10`). Também valem um `.cbz` ou `.zip` com as páginas e um PDF escaneado.
2. Para cada página, o programa acha os blocos de texto, vê onde cada um está e se é fala, efeito sonoro ou placa:
   - **No balão**: apaga só o miolo do balão, sem tocar no contorno nem no desenho, e escreve a tradução no maior espaço que cabe dentro dele.
   - **Fora de balão**, como narração, efeitos sonoros e placas: apaga só as letras, pinta o fundo em volta por cima (inclusive degradês) e escreve a tradução no mesmo lugar, com a mesma cor e inclinação da original, sem passar da borda da imagem. Placas vizinhas de cores diferentes ficam separadas, e um título acima de dois rótulos lado a lado não se junta a eles. As linhas de uma mesma legenda em cima de uma foto, como a de um meme, viram uma frase só, traduzida inteira.
   - Letra clara com contorno escuro, como a de meme, volta do mesmo jeito; letra que se confunde com o fundo ganha um contorno para ser lida.
   - Quadro de formato irregular, como um em L, recebe o texto nas duas partes.
   - Nomes, assinaturas do autor, marcas e endereços de site ficam como estão. Letra pequena é ampliada antes de ser lida, e o japonês, chinês e coreano usam também o leitor de texto feito para essas escritas.
   - Placas e letreiros saem em letra reta, como nas placas de verdade; falas e efeitos, em letra de quadrinho. Placas e efeitos são traduzidos à parte, sem misturar com o contexto das falas.
3. Em **Ver**, compare a página **Traduzida** com a **Original** e passe as páginas com ← e →. Ao lado fica o que foi lido em cada bloco, a tradução e onde ele estava, para conferir. Baixe a página em PNG ou o capítulo inteiro em `.cbz`, que os leitores de quadrinhos abrem.

- **Ordem dos balões** controla a sequência usada como contexto e na lista de conferência. No modo automático, o programa considera os caracteres japoneses nas falas. Para mangás em inglês ou português, selecione **Direita para esquerda (mangá)** antes de enviar. Para quadrinhos ocidentais, use **Esquerda para direita**. A escolha não muda a ordem das páginas.
- A leitura agrupa balões que se sobrepõem na vertical. Páginas com quadros irregulares podem exigir conferência. Em espaços muito pequenos a tradução pode ficar difícil de ler. Consulte o texto ao lado da imagem.
- Onde o texto fora de balão estava, o fundo é refeito por estimativa e pode ficar liso demais em cima de desenho com textura.
- Símbolos que o detector corta pela metade, como uma seta ao lado da palavra, ficam como estão, e a tradução vai ao lado deles.
- Placas de uma palavra só podem sair ambíguas: "OPEN" sozinho pode virar "ABRA" em vez de "ABERTO".
- Com o TranslateGemma 12B instalado (`ollama pull translategemma:12b`, 8,1 GB), o programa também usa esse modelo para revisar falas e placas. Na configuração para 8 GB de VRAM, parte do modelo roda no processador. Carregar os dois modelos pode levar mais de um minuto, especialmente com pouca RAM livre. O Ollama recebe um prazo de 45 segundos de inatividade por modelo. Se o modelo maior estiver ausente ou não puder abrir, o programa usa a tradução do Gemma 4B.
- Mesmo assim, é um tradutor local, menor que o do Google: trocadilhos e frases divididas entre o topo e o pé de um meme podem sair erradas. Confira ao lado de cada bloco o que foi lido e traduzido.
- Letra muito estilizada, como kana desenhado à mão no mangá ou fonte de meme com contorno, pode ser lida errada ("DAITAKU" virou "DATAKU").
- Letras encostadas no desenho, como uma legenda passando por cima de um bicho de pelúcia, podem ficar sem apagar em parte.

## Traduzir documentos

1. Em **Traduzir documentos**, escolha o idioma e envie um PDF, EPUB, Word (`.docx`) ou texto (`.txt`).
2. A tradução vai parágrafo por parágrafo, lembrando dos dois anteriores para manter nomes e termos iguais. Um livro inteiro leva tempo: o andamento mostra o parágrafo atual, e se o programa for fechado a tradução continua de onde parou.
3. Baixe a tradução no mesmo formato. No PDF, o texto ocupa a área original e pode encolher para caber. Blocos sem alteração ficam intactos. Os links da web são mantidos nas posições originais.

- Word e EPUB mantêm os elementos de formatação, inclusive destaques e links. O programa tenta traduzir a frase inteira e alinhar os trechos. Quando isso falha, traduz cada trecho separadamente. Confira a concordância e a posição de destaques em frases com muitas mudanças de estilo.
- O EPUB segue a ordem dos capítulos indicada pelo livro, quando disponível, e preserva código, fórmulas e imagens. O TXT mantém a marca UTF-8 e as quebras entre parágrafos. Parágrafos muito longos são divididos em trechos com contexto.
- A retomada verifica se o texto extraído e o idioma ainda correspondem à tradução salva. Trabalhos antigos de Word e EPUB que estavam incompletos precisam traduzir os trechos novamente para preservar a formatação. Os arquivos já concluídos continuam disponíveis.

- PDF escaneado (só imagem das páginas) não tem texto para ler: use **Traduzir imagens**.
- Livros com proteção contra cópia (DRM) e PDFs com senha não podem ser traduzidos.

Imagens, documentos e vídeos usam a mesma fila e a mesma placa de vídeo: um espera o outro terminar.

## Como funciona

| Etapa | Ferramenta | Onde roda |
| --- | --- | --- |
| Fala para texto | Whisper large-v3-turbo | no seu computador |
| Tradução | Ollama, `gemma3:4b` | no seu computador |
| Voz | vozes do Microsoft Edge (`edge-tts`) | internet: o texto traduzido é enviado à Microsoft |
| Vídeo | ffmpeg | no seu computador |
| Onde está o texto nas imagens | RapidOCR (detector PP-OCR) | no seu computador |
| Ler o texto das imagens | Ollama, `gemma3:4b`, que também enxerga imagens | no seu computador |
| Tradução das imagens | Ollama, `translategemma:12b`, se instalado | no seu computador |
| PDF, Word, EPUB | PyMuPDF, python-docx, lxml | no seu computador |

- O tradutor recebe os trechos anteriores como contexto. Para dublagem em português, o pedido prioriza o tom de uma aula falada no Brasil. Expressões idiomáticas e termos técnicos ainda podem sair literais.
- Quando a resposta vem vazia, é cortada pelo modelo ou falha nas verificações de números, links, opções como `--help` e código entre crases, o programa tenta novamente sem o histórico, reservando o lugar desses elementos. Nessa segunda tentativa, os números voltam com a formatação original. Se a falha persistir, o vídeo ou documento indica erro. Na legenda ao vivo, aparece a fala original. Nas imagens, o texto original pode ser mantido.
- Quando a tradução fica longa demais, o Gemma tenta encurtá-la. O programa descarta versões que falhem nas verificações de números e código ou alterem a contagem de palavras de negação em português. Nesse caso, a voz pode ser acelerada.
- `pipeline.py`: as etapas acima. Idiomas, vozes e modelos ficam no topo do arquivo.
- `live.py`: tradução ao vivo. Escuta o som de um programa ou do computador inteiro (WASAPI loopback), corta a fala nas pausas, em pedaços de 3 a 6 segundos, e usa o mesmo Whisper e o mesmo Gemma das etapas acima.
- `images.py`: tradução de imagens. O detector marca cada linha de texto. As áreas claras e fechadas da página são os balões: linhas no mesmo balão viram um bloco. Fora de balão, só se juntam linhas próximas, com a mesma inclinação e no mesmo fundo contínuo, como as de uma placa. Linhas empilhadas com a mesma cor de letra também se juntam, mesmo com a foto mudando atrás. O Gemma lê o recorte de cada bloco (fora de balão, endireitado; letra pequena, ampliada) e diz se é fala, som, placa ou assinatura; assinaturas não são traduzidas. Em japonês, chinês e coreano, vale a leitura do próprio detector quando ele está seguro. A tradução de quadrinho e placa vai num campo de JSON, para o Gemma não responder ao texto em vez de traduzir. O texto original é apagado: o miolo do balão é pintado com a cor dele; fora de balão, as letras são achadas pelo contraste com o fundo logo em volta e pintadas com esse fundo. Uma cor do outro lado do fundo, só por dentro das letras, é o miolo de uma letra com contorno; letra grossa que enche a linha e passaria por fundo é reconhecida porque o que se tinha por fundo são ilhas dentro das linhas. O texto do balão vai no maior retângulo dentro dele, ou em dois, se o balão for irregular. Primeiro todas as páginas são lidas; depois o Gemma diz em que idioma está o texto e traduz cada bloco, com as falas anteriores de contexto. Com o TranslateGemma instalado, ele traduz de novo, com 16 das 49 camadas na placa para caber junto com o Gemma: trocar um pelo outro custava uns 23 s por imagem. Um modelo só sai da placa depois de fechado de vez (o programa espera), senão o Ollama cai ao abrir o outro. Texto curto que o Gemma deixou igual não é mandado ao TranslateGemma. Fica a tradução dele, menos quando o Gemma deixou um texto curto como está (nome, marca, assinatura, fórmula, que o TranslateGemma traduziria: "TACHYON!" virava "TÁCHION!"), quando ele não traduziu ou quando explicou ou pediu desculpas em vez de traduzir. Texto todo em maiúsculas é traduzido como frase normal e volta em maiúsculas, porque o Gemma erra mais com tudo em maiúsculas.
- `documents.py`: tradução de documentos, um formato por função.
- `app.py`: servidor local e fila. `index.html`: interface.
- `videos/`: cópias dos vídeos, imagens e documentos, e os resultados. Excluir na tela libera o espaço.
- Testes: `.venv\Scripts\python test_pipeline.py`
- Teste opcional da interface com Edge e Playwright para Python instalado separadamente — `python check_ui.py`. O teste intercepta as requisições e usa dados simulados, sem iniciar o servidor ou acessar a biblioteca real.

## Desempenho e memória

- Cada tarefa da fila guarda até 512 traduções na RAM. A tradução com contexto só é reutilizada para o mesmo texto, tipo, idioma de destino e histórico de originais e traduções. A segunda tradução de imagens, pelo TranslateGemma, usa o texto e os idiomas de origem e destino. A memória é descartada ao concluir ou cancelar a tarefa.
- Para os pedidos da fila, o Ollama recebe um prazo de 45 segundos de inatividade para liberar o modelo. Isso reduz o uso de VRAM nas pausas. Uma pausa longa pode exigir recarregamento. O modo ao vivo mantém seu comportamento durante silêncios.
- Frases idênticas de uma mesma dublagem compartilham a síntese de voz. Cada ocorrência mantém seu próprio ajuste de velocidade e posição no vídeo.
- O programa abre as páginas de um capítulo uma por vez e monta o CBZ no disco. É preciso ter espaço para as páginas e o arquivo final.

Em um teste local com a RTX 3060 Ti de 8 GB e o Gemma 3 4B já carregado, traduzir oito placas com quatro textos distintos levou 4,08 s sem reutilização e 2,00 s com reutilização. Os textos resultantes foram idênticos. O ganho depende das repetições. Em um teste separado de leitura de 24 páginas PNG de 1280 × 1600 em um ZIP, o pico de RAM do processo foi de 243,5 MiB mantendo a lista de páginas e 63,3 MiB lendo uma por vez, com os mesmos pixels. Essas medições cobrem etapas isoladas.

## Requisitos

Python 3.11 ou mais novo, ffmpeg e Ollama (`ollama pull gemma3:4b`). Para links, yt-dlp. Para traduzir imagens melhor, `ollama pull translategemma:12b`.
Com placa NVIDIA é bem mais rápido; sem ela, funciona pelo processador.
