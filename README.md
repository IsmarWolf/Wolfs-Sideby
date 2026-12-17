# Sideby

App para Windows para ouvir música junto com amigos, sincronizado: todo mundo na mesma música, no mesmo ponto, cada um no seu Spotify ou YouTube Music.

Um cria a sala e manda um código; o outro cola o código e entra, de qualquer cidade, sem abrir portas no roteador. A fila é de todos, pausar e pular vale para a sala, e quem ficar atrasado é corrigido sozinho. Quem usa Spotify ouve no Spotify, quem usa YouTube Music ouve dentro do próprio app: o Sideby converte o link.

**Baixar:** [Sideby.zip na última versão](https://github.com/IsmarWolf/Wolfs-Sideby/releases/latest). Extraia a pasta e abra o `Sideby.exe` dentro dela (não precisa instalar Python). Depois da primeira vez, é só digitar **Sideby** no menu Iniciar: o app cria o atalho sozinho e o corrige se você mudar a pasta de lugar e abrir o `Sideby.exe` de novo.

**Atualizar:** a partir da 1.5, quando sai uma versão nova o app mostra um aviso no topo; clique em **Atualizar** e ele baixa, fecha e abre de novo já atualizado, com as suas configurações. Quem tem a 1.4 ou anterior baixa o zip uma última vez e extrai por cima da pasta antiga.

<img src="tela.png" alt="Tela do Sideby tocando Blinding Lights na sala, com capa, barra de tempo, controles, volume e a fila" width="360">

## Rodar pelo código (Windows, com Python)

1. Precisa do **Python 3.11 ou mais novo**. Se não tiver, baixe em https://www.python.org/downloads/ e marque **"Add python.exe to PATH"** na instalação.
2. Dê dois cliques em **`iniciar.bat`**. Na primeira vez ele instala o que precisa (uns 30 segundos).
3. Abre uma janelinha do app. A janela preta atrás é o motor do app: deixe aberta. Fechar a janela do app fecha tudo.

Na primeira vez que você criar uma sala, o Windows pode perguntar se o Python pode usar a rede. Clique em **Permitir** (marque redes privadas e públicas se for usar VPN).

## Usando

Na primeira tela: **seu nome**, **onde você ouve** (YouTube Music ou Spotify) e depois **Criar uma sala** ou **Entrar na sala de um amigo** (só o código que ele mandou). Ao criar, aparece o convite: clique em **Copiar convite** e mande pro seu amigo.

A tela principal é parecida com a de "tocando agora" de um app de música:

- **Capa, nome e artista** da música da sala. Se a sala está vazia, mostra o que você está ouvindo. A cor do fundo acompanha a capa.
- **Abrir no YouTube Music / Spotify**: abre a música no seu serviço. O botão ao lado abre no outro serviço, e o que tem o nome mostra quem colocou a música.
- **Botão branco grande**: se a música da sala já está tocando no seu PC, pausa e volta a tocar. Se não, abre ela no seu player.
- **⏮ / ⏭**: volta para a anterior ou pula para a próxima da fila, para todo mundo.
- **Revezar** (ícone à esquerda): a fila toca uma música de cada pessoa, na vez de cada um.
- **Sincronizar** (fone, à direita): quando a música da sala troca, ela abre sozinha no seu Spotify ou YT Music. Quando acaba no seu player, a sala passa para a próxima.
- **Fila da sala** (embaixo): abre a fila. Cole um link do Spotify ou do YouTube Music, um link de playlist (YouTube, YT Music ou Spotify, pública; também álbum do Spotify) para pôr todas as músicas dela na fila, ou escreva `música - artista`. Na aba **Na sala** você vê quem está na sala e o que cada um toca (quem ouve a mesma música fica numa linha só); se alguém estiver ouvindo outra coisa, o **+** põe essa música na fila. Em **Já tocou** fica o histórico, com **na fila** nas que já voltaram para a fila.
- **Pôr a minha na fila / Tocar para a sala**: manda a música que você está ouvindo para a sala.
- **Mini player** (ícone no topo ou no menu ⋮): a janela vira uma barrinha com capa e botões que fica por cima das outras janelas. A seta volta ao tamanho normal.
- No menu **⋮**: convite, trocar entre Spotify e YT Music, mini player e sair (ou fechar a sala, se você criou).

Pelo celular (ou qualquer navegador), dá para entrar abrindo `http://ENDEREÇO-DA-SALA` e colocar músicas na fila. Só não mostra o que você ouve no celular.

## Amigo em outra cidade

Não precisa abrir porta nem ligar UPnP. Ao criar a sala, o app abre um **túnel rápido do Cloudflare** (grátis, sem conta) e põe o endereço dele no código do convite. Na primeira vez ele baixa o `cloudflared` oficial para a pasta `bin` (uns 55 MB). Criar a sala leva até 1 minuto, porque o app espera o endereço do túnel começar a funcionar antes de mostrar o código.

O amigo cola o código em **Entrar na sala de um amigo**. O app dele tenta primeiro o túnel e, se não der, a rede de casa ou a VPN. Pelo navegador, ele abre o endereço `https://….trycloudflare.com` do convite e usa o mesmo código.

Se o túnel não abrir (o app avisa), ainda dá para usar:
- **Mesma rede ou VPN** (Radmin VPN, Tailscale, ZeroTier): crie a sala com a VPN ligada; o código já leva o IP dela.
- **UPnP ou porta aberta no roteador**: em **Configurações avançadas** (desligado por padrão). Não funciona com CGNAT nem com dois roteadores em sequência.

O código do convite leva o endereço do túnel e os IPs do seu PC. Só entra quem tem o código. O endereço do túnel muda a cada sala nova.

## Como funciona por dentro

- **O que está tocando**: o Windows mostra a música atual no controle de mídia (o mesmo do volume). O app lê dali o nome e a capa, sem login nem senha do Spotify ou Google. A capa vai junto para a sala, para os amigos verem.
- **Converter a música**: o app procura a faixa no catálogo do iTunes/Deezer e usa o **song.link** (Odesli) para achar o mesmo som no Spotify e no YouTube Music. Se não achar, abre a busca com o nome da música.
- **Sala**: roda no PC de quem criou. Quem entra pelo túnel passa pela Cloudflare; fora isso, só as buscas de música saem do PC.

## Limites que você pode notar

- **Spotify**: o app abre a música certa no Spotify, mas às vezes você precisa apertar o play.
- **Tocar junto**: com **Sincronizar** ligado, todo mundo fica na mesma música e no mesmo ponto. Pausar, pular, voltar e clicar na barra valem para a sala toda. Se o player de alguém se adiantar ou atrasar mais de uns 2 s, o app corrige sozinho.
- **Anúncios**: com YouTube Premium ou Spotify Premium não aparecem. Entre uma vez na sua conta do YouTube **na aba de música que o app abre** (ela é separada do seu navegador). Sem Premium, o app pula o anúncio quando o YouTube deixa e, quando ele acaba, leva você para o ponto em que a sala está (você perde só o trecho do anúncio, e a sala não espera).
- **YouTube Music**: a música toca dentro da própria janela do Sideby, sem abrir aba nenhuma. Se um vídeo não puder tocar fora do YouTube, o app abre no seu navegador padrão. Para não ter anúncio, use uma vez o menu ⋮ → **Entrar no YouTube Premium** (o player do app tem um login próprio, separado do seu navegador).
- **Volume**: a barrinha embaixo dos botões muda só o seu volume, não o dos outros. Com Spotify ou navegador, ela muda o volume desse programa no misturador do Windows.
- Músicas tocando no celular não aparecem em "Agora ouvindo" (só as do PC).
- O song.link grátis aceita umas 10 buscas por minuto. Se muita gente adicionar música ao mesmo tempo, os links podem demorar alguns segundos.

## Arquivos

- `app.py`: abre a janela e liga tudo.
- `room.py`: a sala (fila, revezamento, quem está ouvindo o quê).
- `nowplaying.py`: lê o que toca no Windows.
- `resolver.py`: converte entre Spotify e YouTube Music.
- `tunnel.py`: abre o túnel do Cloudflare.
- `upnp.py`: abre a porta no roteador (opcional).
- `web/index.html`: a interface.
- `tela.png`: como a tela principal fica.

## Executável (sem instalar Python)

Baixe o `Sideby.zip` na página de releases, extraia e abra o `Sideby.exe` de dentro da pasta. Ele guarda o `config.json` e a pasta `bin` (com o `cloudflared`) ao lado do `.exe`.

O app vem em pasta, não em um `.exe` único: o `.exe` único do PyInstaller costuma ser marcado por engano pelo Windows Defender (`Trojan:Win32/Bearfoos.A!ml`).

Para gerar de novo (o ícone sai de `py -3 tools/make_icon.py`, que precisa do Pillow):

```
.venv\Scripts\python.exe -m pip install pyinstaller
.venv\Scripts\python.exe -m PyInstaller --onedir --noconsole --name Sideby --icon sideby.ico --add-data "web;web" --collect-all winrt --collect-all pycaw app.py
```

Se a porta que o app usa já estiver ocupada por outro programa, o app troca sozinho para a próxima livre. Se a porta da sala estiver ocupada (ou for uma que os navegadores bloqueiam, como 5060), a tela mostra o campo de porta já com uma porta livre: é só criar de novo.
