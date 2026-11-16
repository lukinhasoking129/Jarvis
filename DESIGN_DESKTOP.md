# Jarvis — Central 3D conectada à mesma sessão

A Central agora é uma interface **WebGL/Three.js**, servida por HTTP apenas em
`127.0.0.1`, com um Identificador reativo no centro e os registros reais organizados
em um volume 3D, com relações diretas salvas e agrupamentos secundários. Não é uma
segunda conversa independente nem uma rede semântica inventada. A versão
global permanece **0.15.2**.

## Abrir e usar

1. Encerre uma instância antiga e abra [2_INICIAR.bat](<2_INICIAR.bat>) novamente.
2. A inicialização já abre **Painel**, ou **Compacto** quando a preferência compacta
   está salva. **Central / Painel / Compacto** trocam o layout da mesma página.
   Bandeja e **Ctrl+Alt+J** retomam o layout atual; não abrem o chat Tk antigo.
3. A interface usa o **host nativo Electron já empacotado**. A inicialização implanta
   os fontes locais verificados por hash, sem npm, downloads ou compilação. Não há
   fallback silencioso para uma aba Chrome/Edge: uma aba não garante HUD sempre no topo.
   O root Tk permanece oculto desde antes da construção do App; continua sendo o
   dono da sessão, do modelo, do áudio e das confirmações. Reabrir durante a presença
   ativa solicita foco na superfície existente, sem lançar outra janela.
4. Arraste a cena para orbitar; use a roda para aproximar/afastar. Busque registros
   à esquerda, filtre um grupo ou clique em um nó para consultar seus detalhes.
5. A conversa à direita envia pelo mesmo `App.send` do painel. **Usar voz** e
   **Interromper** chamam as ações existentes, sem capturar áudio no navegador.
   **Central / Painel / Compacto** alternam **na mesma página e com o mesmo visual**:
   **Central** é a janela grande de exploração; **Painel** é um HUD de **420×560** no
   canto inferior direito da área útil, sempre sobre janelas normais. Arraste o cabeçalho
   para reposicioná-lo; a barra dos três modos continua acessível acima da conversa.
   **Compacto** é apenas a esfera **112×112**, transparente e também sempre no topo:
   clique para abrir o menu **240×360**, arraste a esfera para movê-la. O menu oferece
   os três modos, configurações, voz, interromper, ocultar e movimento reduzido.
   **Esc**, clicar fora ou mudar de aplicativo fecha o menu sem roubar o foco.
   Central volta a ser uma janela normal, sem sempre-no-topo. Os tamanhos são unidades
   lógicas e limitados à área útil do monitor. Grafo e detalhes ficam reservados à
   Central, sem apagar a seleção: **Contexto selecionado ↗** volta a ela.
   Conversa, rascunho, modelo e sessão não são recriados ao mudar de modo.
   **Configurações** abre somente o formulário auxiliar em Sistema, com seleção
   do modo de conversa e ações de iniciar/parar. Se a sessão estiver ocupada, abre
   um pequeno controle com **Parar conversa**, sem desbloquear configurações.
   **Revisar aprendizados** abre a revisão existente. Esses formulários usam Tk,
   mas não revelam o chat desktop antigo.
6. **Animação ativa** é o padrão; o botão alterna **Movimento reduzido** e salva a
   escolha neste navegador. A preferência do Windows não desativa silenciosamente
   a animação. Reduzido congela movimentos automáticos, mantendo interação e níveis.
7. Fechar o host nativo dedicado é detectado pelo processo dono e mostra apenas um
   lançador de recuperação. Para páginas não identificadas como esse host, há tolerância
   de 1,5 s após saída e recuperação após 90 s sem heartbeat; recargas não devem piscar. O lançador não contém chat e não reabre o navegador
   automaticamente: oferece os três modos, configurações e encerrar. A sessão e o
   modelo continuam ativos. O host nativo acompanha o PID do Jarvis e encerra quando
   o dono termina; nenhum Chrome externo é encerrado.

Abrir a interface não seleciona nem inicia um modelo. Configure local/Gemini pelo
formulário **Configurações → Sistema**; as confirmações continuam em diálogos Tk
auxiliares. Não há fallback automático entre provedores.

## Identificador e contexto

- **Em repouso:** Identificador azul. Ele é a identidade visual do Jarvis, não uma memória.
- **Você digitando:** ciano, resposta visual à composição de texto.
- **Entrada de voz ativa:** verde/turquesa; deformação pelo nível de entrada observado.
- **Jarvis falando:** saída diferenciada com destaque âmbar/violeta; deformação pelo
  nível PCM observado nas rotas WAV/Live. Na saída MP3, o estado acompanha a reprodução,
  mas a interface informa quando não há medidor — não inventa amplitude.
- **Processando:** violeta, ligado ao estado real da solicitação, não à palavra usada
  na mensagem de status nem a áudio que ainda está apenas na fila.

Com **zero registros**, há **zero nós de memória e zero ligações de registros**.
Grades, planos de luz e o Identificador são cenário explicitamente decorativo; não
há poeira/partículas apresentadas como conhecimento. Os nós derivam da página atual
de memória/aprendizados do workspace, até **150 registros**, com as restrições de
paginação/filtro existentes. Os nós têm posições determinísticas em profundidade,
com afastamento do núcleo e espaçamento entre registros; o agrupamento não os força
a um anel/plano uniforme. A identidade central é uma retícula orbital vetorial,
sem o J gigante sobre a esfera.

As linhas ciano espessas, com direção e rótulo, representam **relações diretas
persistidas entre memórias ativas**, não ligações geradas só para preencher a cena.
São tubos 3D físicos: a espessura não depende de `linewidth`, ignorado em muitos
renderizadores WebGL. Selecione um nó para destacar seus vizinhos realmente ligados,
ver os rótulos e a lista de relações; em seus detalhes, escolha outra memória e um
rótulo para criar uma ligação ou remova uma existente. O formulário aguarda o recibo
do Jarvis: comando recebido na fila não significa alteração gravada. Propostas,
arquivos, memórias esquecidas e itens fora da página atual não viram destinos válidos.
Os traços fracos até grupos são apenas associações **literais por tipo/origem**,
distintas das relações nó-a-nó. Nenhuma descoberta semântica automática foi adicionada.
Esquecer um registro continua sendo uma ação do sistema de memória, não apagar uma
forma do cenário.

A conversa web é um espelho limitado às **40 mensagens recentes**, com texto de cada
mensagem limitado em bytes. Conteúdo truncado não substitui o histórico do painel.
Um recibo do dono da sessão distingue comando enfileirado de envio aceito: falhas
mantêm a composição para nova tentativa; não há reenvio automático.

## Avisos visuais silenciosos

- **Novo nó/aprendizado:** popup nos três modos — Central, Painel e Compacto — após
  a criação validada de uma proposta nova. O aviso pendente diz **Aguarda sua revisão**;
  não afirma que a memória já foi aprovada. Autonomia já autorizada pode produzir um
  recibo aprovado, identificado separadamente. Duplicatas, falhas e propostas inválidas
  não anunciam um nó novo. Não se tenta mostrar pensamentos privados do modelo.
- **Tarefa/resposta pronta:** popup **somente no Compacto**. Nos outros modos o evento
  continua na caixa de avisos, sem popup nem entrega atrasada ao entrar no Compacto.
- Os dois avisos respeitam a preferência de notificações e exigem uma interface ativa.
  São visuais, sem voz, som ou notificação de bandeja; não ativam a janela nem mostram
  conteúdo privado da memória/resposta. Duram seis segundos, clique só dispensa e
  rajadas atualizam um único aviso. Ao sair do Compacto, um aviso de tarefa fecha;
  um aviso de novo nó continua válido nos outros modos.

## Arquitetura e limites

- [Transporte local](<central_web_server.py>): porta efêmera, token novo por início,
  validação de Host/Origin, sem CORS aberto, ativos em lista fixa, comandos até 8 KiB,
  fila limitada e snapshot até 1 MiB. Protege contra acesso casual entre páginas;
  **não é isolamento contra outros processos ou usuários maliciosos do computador**.
- [Ponte da sessão](<central_web_host.py>): HTTP apenas lê snapshots e enfileira comandos.
  A thread dona de Tk consulta widgets e executa as ações; callbacks de áudio publicam
  somente sinais simples e limitados.
- [Interface WebGL](<central_web.js>): Three.js 0.160.1 incluído localmente, com
  [licença MIT](<vendor/THREE-LICENSE.txt>); sem CDN ou fontes remotas em execução.
  Não usa o servidor legado de galáxia nem sua rota de inferência separada.
- Uma cadeia de animação, pixel ratio limitado a 1,5, solicitação de renderização em
  torno de 30 quadros/s (10 com movimento reduzido), parada de desenho quando a aba
  fica oculta. Atualizações HTTP aproximadamente a cada 250 ms, sem sobreposição;
  no host nativo oculto/minimizado, 1 s para receber a retomada pela bandeja/atalho.
  São limites de agendamento, **não resultados de FPS, CPU, RAM ou bateria**.
- O navegador e o modelo têm seus próprios custos de memória. Não há garantia de
  desempenho em qualquer GPU. A Central não treina pesos nem torna a inferência mais rápida.

Inicialização, bandeja, atalho, botões e recuperação usam a interface web compartilhada.
Os widgets Tk antigos permanecem como adaptadores internos de compatibilidade para
runtime/histórico; não são a superfície de chat nem de recuperação. Configurações e
confirmações auxiliares ainda usam Tk. O comando web de layout aceita somente
`central`, `panel` ou `compact`, sem iniciar inferência, alterar permissões ou transportar
a conversa para outro provedor.

## Evidência da teia e dos avisos — revisão atual

- [Regressão completa](<archive/cleanup_2026_11_13/history/VALIDACAO_TEIA_REGRESSAO.json>): **1.421 testes em 341,724 s,
  OK (3 ignorados)**, saída Python **0**, fontes inalteradas; ensaio total 345,119 s.
  Sintaxe Python verificada antes da execução. Inclui o transporte real autenticado
  com App/Tk/SQLite temporários, deduplicação e os caminhos Local/Econômico/Live dos avisos.
- Contrato nativo: **7 testes Node aprovados**, além da sintaxe do frontend/main/preload.
- Esses testes não são inferência de modelo, chamada Gemini ou teste de áudio físico.
  A validação visual da teia tem relatório próprio; os resultados do HUD abaixo são
  históricos e não substituem o ensaio da revisão atual.

## Evidência do HUD nativo flutuante

- [Ensaio real do HUD](<archive/cleanup_2026_11_13/history/VALIDACAO_HUD_FLUTUANTE.json>): **PASS em 25,293 s**, com
  fontes inalteradas. Electron em janela real Windows, área útil do monitor e estilos
  Win32 consultados diretamente: Painel 420×560 e esfera 112×112 sempre no topo;
  Central normal 1280×800. Menu 240×360 com âncora inferior direita preservada.
- Região nativa confirmada: cantos transparentes e intervalo entre menu/esfera ficam
  fora da região que recebe cliques; o centro do menu e da esfera continuam ativos.
  Movimento nativo e retorno testados com tolerância de dois pixels lógicos por DPI.
- Alternância pelos controles reais, mesma página/WebContents, conversa, rascunho,
  seleção, modelo e sessão preservados; minimizar/ocultar e retomar pelo caminho da
  bandeja; fechamento recupera o lançador sem chat antigo.
- Frames avançando, núcleo/arestas alinhados, um único loop, geometrias estáveis,
  movimento reduzido congelado e **zero exceções JavaScript/pedidos externos** observados.
- Capturas: [Painel HUD](<archive/cleanup_2026_11_13/history/validation_floating_hud/painel_420x560.png>),
  [esfera](<archive/cleanup_2026_11_13/history/validation_floating_hud/compacto_bola_112x112.png>) e
  [menu da esfera](<archive/cleanup_2026_11_13/history/validation_floating_hud/compacto_menu_240x360.png>).
  O halo branco da composição transparente foi corrigido com source-over apenas
  no Compacto, mantendo a composição original nos outros modos.
- Suíte completa final: **1.388 testes em 361,989 s, OK (3 ignorados)**, saída Python
  explícita **0**. Contrato nativo: **7 testes Node aprovados**; sintaxe do frontend,
  main e preload verificada. [Resumo de regressão](<archive/cleanup_2026_11_13/history/VALIDACAO_HUD_REGRESSAO.json>).
- App/bancos/perfil temporários, inferência e áudio simulados; WebGL por SwiftShader.
  Não é prova de desempenho da GPU física, hardware de áudio ou chamada Gemini.
- O Electron **25.7.0 já empacotado é legado e não foi atualizado**. A navegação/rede
  ficam restritas ao servidor local e a bridge tem ações fixas, mas isso não substitui
  manter o runtime atualizado. O perfil é efêmero: preferências web, incluindo movimento,
  duram nesta instância da janela e não devem ser tratadas como persistência entre reinícios.

## Evidência anterior da unificação dos botões — não é reteste da substituição

- **100 testes focados aprovados em 60,695 s**, incluindo 14 novos testes de modos:
  validação estrita do protocolo, troca somente no owner Tk, reutilização de janela,
  aliases dos botões e preservação de sessão, runtime, widgets e composição.
- [Ensaio dos três modos](<archive/cleanup_2026_11_13/history/VALIDACAO_MODOS_WEB.json>) usa o App real com bancos
  temporários e Chrome headless/ANGLE SwiftShader. Exercita Central em 1280×800,
  Painel em 1280×800, 900×700 e 640×480, Compacto em 640×480, 420×600 e 360×640.
  Verifica controles alcançáveis, ausência de transbordamento horizontal, frames e
  tempo de animação avançando, um único loop, geometrias estáveis após upload inicial,
  conversa/rascunho/seleção preservados e grafo oculto somente nos modos menores.
- Naquele ensaio, troca pelo host e recarga mantiveram o layout; sair restaurava o
  desktop antigo. Esse último comportamento foi substituído pelo lançador sem chat.
  Sem exceções JavaScript ou pedidos externos observados naquela rodada; hashes estáveis.
- Capturas reais com dados sintéticos: [Painel](<archive/cleanup_2026_11_13/history/validation_web_modes/panel_1280x800.png>),
  [Compacto 420×600](<archive/cleanup_2026_11_13/history/validation_web_modes/compact_420x600.png>) e
  [Compacto 360×640](<archive/cleanup_2026_11_13/history/validation_web_modes/compact_360x640.png>).
- Sintaxe: sete fontes Python e JavaScript aprovados. Não é uma suíte completa,
  nem teste de inferência, voz física, GPU física ou desempenho prolongado.

## Evidência anterior da correção de movimento e janelas — não é reteste global

- **160 testes focados aprovados em 28,101 s**, incluindo transições reais Tk,
  reutilização da Central, recarga sem piscar, recuperação após fechamento e
  validação estrita do heartbeat. Não é uma nova suíte completa do projeto.
- [Ensaio de movimento](<archive/cleanup_2026_11_13/history/VALIDACAO_CENTRAL_MOVIMENTO.json>): **PASS em 26,204 s**.
  O Chrome percorreu frames de animação em repouso, arrastou a câmera até a vista
  traseira (yaw inferior a −3 rad), confirmou o Identificador centrado, trocou
  Central/Painel na mesma página, persistiu movimento reduzido e restaurou os
  controles desktop após sair da página. Preferência Windows reduzida foi simulada
  para conferir que a escolha padrão do Jarvis segue ativa.
- Núcleo e arestas compartilham geometria/deformação; projeção usa a matriz atual
  da câmera. Contagens de geometrias ficaram estáveis durante o movimento. Sem
  exceções JavaScript ou requisições externas observadas; hashes estáveis.
- Capturas atuais: [vista orbital](<archive/cleanup_2026_11_13/history/validation_central_motion/central_orbit.png>) e
  [Painel com o mesmo visual](<archive/cleanup_2026_11_13/history/validation_central_motion/central_panel.png>).
  Chrome headless/SwiftShader e voz simulada: **não comprova FPS na GPU física**.

## Evidência anterior da integração web — não é reteste desta correção

- Regressão focada: **152 testes aprovados em 24,918 s**, cobrindo transporte,
  ponte App/Tk, recibos de envio, áudio, workspace e inicialização. Sintaxe de
  **11 fontes Python** e verificação sintática JavaScript aprovadas.
- Navegador: **PASS em 16,785 s**, sem exceções JavaScript nem pedidos externos
  observados na página e com hashes das fontes estáveis. Recusa de envio preserva
  a composição; envio de 5.000 caracteres é confirmado mesmo com espelho truncado.

[Validação de navegador](<archive/cleanup_2026_11_13/history/VALIDACAO_CENTRAL_WEB.json>) executa o App real com bancos
SQLite temporários e abre os ativos servidos em Chrome headless, WebGL via ANGLE
SwiftShader. Verifica zero nós no caso vazio, 18 e 150 registros sintéticos, busca,
seleção, cinco estados de atividade, envio pela ponte, viewport 1560×940 e 980×740,
erros JavaScript e pedidos externos. As capturas são da página real, não imagens geradas:

- [Sem registros](<archive/cleanup_2026_11_13/history/validation_central_web/central_empty.png>).
- [Com registros de teste](<archive/cleanup_2026_11_13/history/validation_central_web/central_records.png>).
- [Estado de saída de voz simulado](<archive/cleanup_2026_11_13/history/validation_central_web/central_speaking.png>).
- [Janela menor com 150 registros](<archive/cleanup_2026_11_13/history/validation_central_web/central_compact.png>).

Os modelos, microfones e alto-falantes são substituídos por fixtures. Os sinais de
voz nos PNGs são **simulados**, não gravações de hardware. O ensaio usa rede loopback
real; não comprova Gemini, compreensão do modelo, áudio físico, DPI Windows nativo,
GPU física ou uso prolongado. A regressão focada cobre transporte, App/Tk, áudio e
modos existentes; não representa uma nova suíte completa de todo o projeto.

## Evidências anteriores — não são retestes da Central web

- [Validação da galáxia Canvas anterior](<archive/cleanup_2026_11_13/history/VALIDACAO_GALAXIA_CENTRAL.json>): 676 itens,
  casos vazio/64 registros e identidade do chat; anterior e substituída visualmente.
- [Redesenho desktop original](<archive/cleanup_2026_11_13/history/VALIDACAO_DESIGN_DESKTOP.json>) e
  [regressão original](<archive/cleanup_2026_11_13/history/VALIDACAO_DESIGN_TESTES.json>): 475 testes e nove cenários de
  modos/15 formulários naquele incremento, não executados novamente por este relatório.
- [Capacidades](<CAPACIDADES.md>), [guia principal](<LEIA-ME.md>) e
  [memória](<GUIA_MEMORIA.md>) documentam as permissões e limites dos serviços existentes.
