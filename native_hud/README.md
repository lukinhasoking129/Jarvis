# Host nativo HUD (offline)

Fontes versionáveis para o Electron 25.7 já empacotado. `native_wrapper.deploy_native_hud()` grava os três arquivos CJS em `resources/app/jarvis-hud/<sha256>/` e só depois troca `package.json` atomicamente. O original `lib/main.js` não é alterado. Nenhum npm, download ou build ocorre ao iniciar. Cada reutilização verifica os bytes do bundle e o hash preservado do main original. Diretórios de versões anteriores permanecem para não invalidar processos em andamento.

`launch_native_app(url)` mantém a assinatura, retorna `subprocess.Popen` ou lança `NativeHUDUnavailable` com mensagem sanitizada. Não retorna fallback/navegador. URL aceita somente `http://127.0.0.1:<porta>/#token=<32..128 caracteres URLsafe>`, sem query, aliases ou credenciais. O token não é escrito em arquivos ou logs pelo launcher; como todo argumento de processo, fica acessível a ferramentas locais com acesso ao processo.

O argumento customizado deve ser `--jarvis-url=<URL>` em um único item: Electron25 encerra antes de executar o main quando uma URL solta segue `--jarvis-url`. O launcher também fornece `--jarvis-owner-pid=<PID>`; o host verifica a existência do owner a cada1s com sinal0 e encerra a si próprio quando o processo Jarvis desaparece, sem terminar processos alheios. Popen recebe `_jarvis_native_hud=True` para identificação do processo dedicado. O owner é opcional para validadores que gerenciam o próprio processo.

## Bridge

`window.jarvisWindow` é congelado no preload sandboxed. Contrato `apiVersion: 1`:

- `features`: `nativeHUD`, `transparent`, `alwaysOnTop`, `sameWindow`, `moveBy`, `shape`.
- `setPresentation({layout: 'central'|'panel'|'compact', menuOpen: boolean})`: Promise do estado nativo. Sempre a mesma BrowserWindow/WebContents, sem navegação/reload.
- `minimize()`, `hide()`, `show()` (restore/show/focus), `close()`: Promise. Fechar destrói a janela; ocultar preserva a página.
- `moveBy({dx,dy})`: Promise `{x,y}`; só flutuantes, deltas finitos de até512 DIP/eixo, clamp da workArea. Drag de painel também pode usar `-webkit-app-region: drag` e controles `no-drag`.
- `getState()`: Promise `{layout,menuOpen,bounds,workArea,displayId,alwaysOnTop,visible,minimized,webContentsId,nativeWindowHandle,shape,features}`. Handle hex little-endian, sem URL/token; destinado a diagnóstico nativo.

A janela inicia oculta até a primeira apresentação. Renderer deve aplicar o primeiro snapshot usando a bridge; falha em20s mostra erro explícito e encerra. Central1280×800/clamp e redimensionável, topmost falso; painel420×560/24 DIP das bordas inferior/direita/topmost; compacto112×112, menu240×360. Alternância preserva central bounds e âncora inferior/direita flutuante/monitor. Mudanças de workArea/monitor reaplicam clamp.

## Compacto / hit-test

Fechado usa região circular nativa112×112. Aberto usa união do menu240×232 em(0,0), gap transparente16 DIP, e círculo112×112 em(128,248). CSS precisa seguir essas áreas: a região transparente inferior esquerda não recebe cliques. Painel/Central têm regiões nativas arredondadas16 DIP. `setShape` controla hit-test nativo, não apenas pixels alfa.

## Segurança e perfil

Janela frameless transparente, sandbox/contextIsolation verdadeiros e nodeIntegration falso; sem webview, permissões, downloads, window.open, navegação ou redirecionamento. Todas as requisições precisam pertencer à origem HTTP loopback exata da sessão. IPC só aceita mainFrame/mesmo WebContents/origem e ações fixas. Perfil userData temporário por processo salvo em diretório temporário e remoção best-effort ao sair; partição sem persistência. Nada usa perfil pessoal. Se teste fornece `--user-data-dir=<temporário>`, o validador é responsável pela limpeza.

O executável antigo não ganha atualizações de segurança automaticamente: Electron25 é legado e a implantação offline não o atualiza. Autenticação local e confinamento não substituem atualizações do runtime.

## Validação

- `.venv\Scripts\python.exe -m unittest tests.test_native_wrapper -v` testa deploy em diretórios temporários, integridade, validação e Popen mockado.
- `node --test tests/test_native_hud.cjs` testa geometria e contrato Electron mockado. **Não comprova** transparência, topmost ou hit-test Win32 reais.
- Teste real separado deve chamar deploy e executar o runtime existente com servidor temporário, `--jarvis-url=<URL> --user-data-dir=<temporário> --remote-debugging-address=127.0.0.1 --remote-debugging-port=0`. Só o teste habilita CDP; produção não o adiciona. Conferir HWND styles/topmost/rect/região, frames e WebContents únicos, ponte, expansão/fechamento, drag e restauração. Não imprimir/gravar a URL autenticada; fechar apenas processos criados pelo teste.
