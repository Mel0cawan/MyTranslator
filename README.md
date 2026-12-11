# MyTranslator

Traduz vídeos de aulas para outro idioma, com legenda e voz dublada.

## Usar

1. Deixe o Ollama aberto e dê dois cliques em `MyTranslator.bat`.
2. Clique em **Nova playlist** (ou **Traduzir vídeos** para vídeos avulsos), escolha idioma e voz e monte a lista: cole links (de vídeos ou de uma playlist do YouTube) e arraste arquivos. Eles são traduzidos e aparecem na ordem da lista.
   Em **Editar playlist**, na lista lateral, você renomeia a playlist e os vídeos, muda a ordem, move vídeos entre playlists, adiciona mais vídeos ou exclui a playlist.
3. Quando terminar, assista ali mesmo, alternando voz e legenda, ou baixe o MP4 dublado e a legenda SRT. Cada aula continua de onde você parou. Na tela do vídeo, **Renomear ou mover** troca o nome ou a playlist, e **Excluir vídeo** apaga a tradução. Clique com o botão direito em um vídeo ou playlist da lista lateral para ver os atalhos: mover para outra playlist com um clique, renomear, mudar a ordem, baixar e excluir. No teclado, F2 renomeia o vídeo ou a playlist em foco, e Alt+↑ e Alt+↓ mudam a ordem.

Se fechar o programa no meio, ele continua de onde parou na próxima vez.

## Legenda ao vivo

Para aulas que não dá para baixar, como os cursos da Udemy, assista no próprio site e deixe o MyTranslator legendar o som:

1. Clique em **Legenda ao vivo**, escolha o idioma e clique em **Ligar legenda**.
2. Uma janela pequena abre na frente de tudo. Arraste-a para onde quiser, por exemplo embaixo do vídeo.
3. Dê play na aula. Cada fala aparece traduzida alguns segundos depois. A lista completa fica na tela do MyTranslator.

- O programa só escuta o som que sai do computador, como a Legenda ao Vivo do Windows. Nada é baixado nem gravado: o áudio e o texto ficam na memória e somem ao fechar o programa.
- O som precisa sair pela saída de som padrão do Windows. Se trocar de fone ou alto-falante, ligue a legenda de novo.
- A legenda ao vivo e a tradução de vídeos dividem a placa de vídeo. Com a legenda ligada, os vídeos esperam na fila. Com um vídeo sendo traduzido, a legenda espera ele terminar.

## Como funciona

| Etapa | Ferramenta | Onde roda |
| --- | --- | --- |
| Fala para texto | Whisper large-v3-turbo | no seu computador |
| Tradução | Ollama, `gemma3:4b` | no seu computador |
| Voz | vozes do Microsoft Edge (`edge-tts`) | internet: o texto traduzido é enviado à Microsoft |
| Vídeo | ffmpeg | no seu computador |

- Quando a tradução fica longa demais para o tempo da fala original, o Gemma reescreve a frase mais curta, sem perder o sentido, em vez de acelerar a voz.
- `pipeline.py`: as etapas acima. Idiomas, vozes e modelos ficam no topo do arquivo.
- `live.py`: legenda ao vivo. Escuta o som do computador (WASAPI loopback), corta a fala nas pausas, em pedaços de 3 a 6 segundos, e usa o mesmo Whisper e o mesmo Gemma das etapas acima.
- `app.py`: servidor local e fila. `index.html`: interface.
- `videos/`: cópias dos vídeos e resultados. Excluir um vídeo na tela libera o espaço.
- Testes: `.venv\Scripts\python test_pipeline.py`

## Requisitos

Python 3.11 ou mais novo, ffmpeg e Ollama (`ollama pull gemma3:4b`). Para links, yt-dlp.
Com placa NVIDIA é bem mais rápido; sem ela, funciona pelo processador.
