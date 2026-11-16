# VoiceStudio / OmniVoice no Jarvis

## O que foi integrado

O Jarvis tem um provedor opcional `tts:voicestudio`. Ele envia **texto** a um
VoiceStudio local já iniciado e reproduz WAVs completos pela saída selecionada do
pipeline. Piper continua disponível separadamente e permanece o padrão. Não é
necessário instalar Torch ou o VoiceStudio no ambiente Python do Jarvis.

**Instalar o aplicativo não significa ter OmniVoice pronto.** É preciso preparar
os pesos, selecionar OmniVoice e fornecer um perfil de voz. Abrir/salvar o painel
não testa servidor, não baixa modelos e não gera voz. Não há troca automática para
Piper, Edge ou nuvem se o motor escolhido falhar. A seleção explícita OmniVoice
agora também vale para a saída do **Econômico** e do **Gemini Live**. O provedor de
inteligência/conexão continua o mesmo; apenas a síntese da resposta muda. Com Piper
selecionado, a rota local usa Piper e as rotas remotas mantêm suas vozes legadas.

## Preparação no VoiceStudio

1. Obtenha o aplicativo Windows x64 pela [release oficial v0.5.7](https://github.com/debpalash/VoiceStudio/releases/tag/v0.5.7).
   O instalador oficial chama-se `VoiceStudio-0.5.7-win-x64.exe`, tem 222263756 bytes
   e SHA256 `76c6385d404ae9f11b9e47d42996432ea4cd6c065afb06718c4842b39020cd80`.
   A verificação de hash comprova igualdade com o artefato publicado, não uma
   auditoria de segurança do programa. Não execute um arquivo de hash diferente.
   O instalador foi baixado para a pasta Downloads e teve esse SHA256 conferido;
   a verificação Authenticode retornou **NotSigned**. Ele **não foi executado**.
   Essa ausência de assinatura deve ser considerada antes de instalar o aplicativo.
2. Instale-o **separadamente** do Jarvis. Conclua a preparação inicial do aplicativo
   e os downloads do motor **OmniVoice**, aceitando os termos aplicáveis. O primeiro
   download exige internet; ter uma API loopback não impede o outro aplicativo de
   acessar a rede para obter pesos.
3. Selecione **OmniVoice como motor TTS ativo**. Mantenha esse servidor dedicado
   sem trocar o motor durante o uso pelo Jarvis.
4. Crie um perfil com áudio de referência próprio ou autorizado, ou prepare e
   bloqueie uma voz projetada no VoiceStudio. Copie o **ID exato do perfil salvo**,
   não apenas seu nome. Perfis sem áudio preparado e apelidos como `default` ou
   `alloy` são recusados para evitar uma voz genérica inesperada.
5. Deixe a API em execução. O endereço documentado é `http://127.0.0.1:3900`;
   confirme a porta usada na sua instalação. Não exponha a API na rede.

A aplicação VoiceStudio e seus motores têm licenças próprias. A integração usa
seu protocolo HTTP; não incorpora código do VoiceStudio nem instala seu conjunto
de dependências dentro do Jarvis. O aplicativo upstream informa AGPL-3.0;
OmniVoice upstream informa Apache-2.0. Verifique também os termos de perfis/pesos.

## Configuração no Jarvis

1. Reinicie o Jarvis depois desta atualização e encerre a conversa ativa.
2. Abra **Preferências → Áudio → Motor de voz local · Piper / VoiceStudio OmniVoice…**.
3. Selecione **VoiceStudio · OmniVoice local HTTP**.
4. Preencha URL, **ID do perfil**, idioma (`Portuguese` por padrão) e tempo limite
   (180 s padrão, configurável de 1 a 600 s).
5. Se a API exigir uma chave, indique somente o **nome da variável de ambiente**
   definida fora do Jarvis. Não cole a chave no formulário. Inicie o Jarvis em um
   processo que receba essa variável; seu valor não é gravado nas preferências.
6. Salve, mantenha **falar respostas** habilitado e inicie a rota desejada:
   local, Econômico ou Natural/Live. A configuração é congelada para a sessão.
   Para voltar, encerre a sessão e selecione Piper.

### Diferenças entre as rotas

- **Local:** o modelo de texto selecionado continua responsável pela resposta;
  OmniVoice sintetiza depois que o texto está disponível. A confirmação falada
  antecipada fica desativada para OmniVoice, evitando uma síntese fria antes de
  iniciar o modelo. O feedback visual continua imediato.
- **Econômico:** o texto Gemini é mostrado antes da síntese local. A resposta
  falada forçada por entrada de voz e o botão de repetir também respeitam a
  seleção OmniVoice, sem trocar silenciosamente para Edge.
- **Live:** mantém Gemini Live e seu microfone. Aguarda a transcrição de saída
  completa do turno e só então envia esse texto ao OmniVoice. **Não é fala
  nativa em tempo real do OmniVoice.** O PCM gerado pelo Gemini é descartado,
  não toca em paralelo, mas **continua podendo ser cobrado**. Interromper limpa
  falas pendentes e cancela a espera HTTP; não mata inferência no VoiceStudio.
  A própria transcrição do Gemini pode conter erros. Use fones para evitar
  realimentação acústica; não foi validado cancelamento de eco no hardware.

A saída externa usa o dispositivo nomeado selecionado, fila de substituição
limitada e tokens por instância. Eventos antigos não concluem uma fala nova.
O limite de espera da saída Econômico/Live abrange a frase completa; em caso de
falha o texto permanece disponível e não há nova tentativa automática.

O ID de perfil não pode ser inferido sem acessar sua instalação e suas vozes.
Nenhuma voz foi clonada, nenhum arquivo de referência foi enviado pelo Jarvis e
nenhum perfil pessoal foi selecionado automaticamente.

## Demora na CPU e fala interrompida entre frases

O controle **Etapas de síntese (menos = mais rápido)** envia `num_step` à API
OmniVoice. Configurações antigas continuam em **16 etapas**; o intervalo aceito no
Jarvis é de 1 a 32, somente números inteiros. Para experimentar menor esforço de
cálculo na CPU, encerre a sessão, abra as preferências de voz e experimente **8**,
sem alterar o ID do seu perfil. Menos etapas pode prejudicar clareza, fidelidade
e pronúncia; não existe garantia de tempo ou de redução proporcional. A configuração
não muda automaticamente e não instala aceleração nem troca a voz por outro motor.
Se a qualidade piorar, volte para 16. Reinicie o Jarvis atualizado antes de salvar.

O cliente aguarda um WAV completo por trecho. Uma resposta com vários pontos finais
vira várias requisições sequenciais, com pré-busca de no máximo um próximo trecho;
o primeiro ponto **não** é um corte intencional do restante. Na saída externa
Econômico/Live, o prazo configurado vale para **a fala inteira**, incluindo síntese
e reprodução, não se renova a cada frase. O painel agora informa qual trecho está
falando ou aguardando e, em caso de falha, quantos foram reproduzidos; preserva o
texto integral sem repetir automaticamente os trechos anteriores. Uma espera de
170 s no primeiro trecho pode deixar pouco prazo para os demais, mas só esse tempo
não prova que uma execução específica tenha expirado.

O computador observado usa Intel UHD e OmniVoice reporta `cpu_only`. Estar
`ready/loaded` não torna a geração em tempo real. Não aumente o prazo esperando
mais velocidade. Parar/repetir pode deixar uma geração antiga no servidor: cancelar
HTTP não mata a inferência. Evite acumular pedidos enquanto o VoiceStudio ainda está
processando. Não foi realizada nova síntese real para medir o efeito das 8 etapas.

## Se as preferências não forem salvas

O painel apresenta uma explicação específica para recusas conhecidas e preserva os
campos. Não é necessário testar conexão ou sintetizar áudio para salvar.

- **Conversa/pipeline aberto:** encerre a sessão pelo botão de parar/pausar e aguarde
  o encerramento. Uma sessão local aberta, mesmo entre respostas, bloqueia a troca.
- **URL:** use somente `http://127.0.0.1:3900` (ou sua porta local), sem `/profiles`,
  outro caminho, parâmetros ou credenciais. `localhost` não é aceito neste contrato.
- **Perfil:** cole apenas o valor de `id`, sem aspas, JSON ou endereço completo.
- **Idioma:** use `Portuguese`, `português`, `pt-BR` ou um código de duas letras.
- **Tempo limite:** número finito de 1 a 600 segundos; `180` é uma opção válida.
- **Chave:** o campo é opcional e recebe um nome como `VOICESTUDIO_API_KEY`, nunca
  a chave em si. Deixe vazio se o servidor não exige autenticação.
- **Disco:** se a gravação falhar, verifique espaço e permissão na pasta de dados;
  o motor anterior permanece selecionado.

Somente erros locais conhecidos têm explicação detalhada; falhas inesperadas
continuam sem expor mensagens brutas que possam conter segredos. Reinicie o Jarvis
para carregar a correção do formulário; isso não prepara o modelo VoiceStudio.

## Contrato e limites importantes

- Configuração aceita somente HTTP em `127.0.0.1` numérico, sem caminhos, credenciais
  na URL, proxy de ambiente ou redirecionamento. API key por referência de ambiente.
- Aquecimento consulta apenas `GET /profiles/{id}` e `GET /engines/tts`. Não aquece
  pesos nem usa a rota de áudio do perfil, que pode sintetizar no servidor.
- Síntese usa `POST /v1/audio/speech` com modelo `omnivoice`, perfil explícito,
  idioma `pt` para português e formato `wav`.
- **Limite upstream:** no commit auditado, informar `model=omnivoice` ainda resolve
  o motor ativo. O Jarvis verifica OmniVoice disponível antes e depois de cada WAV
  e descarta áudio se observar uma troca, mas isso não é uma trava atômica nem
  detecta troca-e-retorno ou um servidor desonesto. Use um servidor confiável e
  dedicado; a API não fornece atestado criptográfico do motor da resposta.
- WAV inteiro validado antes de tocar: PCM16 mono/estéreo, 8–96 kHz, RIFF completo,
  máximo 16 MiB e 120 s. Sem MP3/float/RF64 nem conversão silenciosa de formato.
- Texto por requisição até 4096 caracteres. Segmentação em frases, um WAV completo
  por segmento, com pré-busca de apenas um próximo segmento. Não é streaming de
  tokens/PCM nativo do OmniVoice.
- Cancelar fecha/descarta a requisição HTTP; **não garante interromper inferência
  já iniciada dentro do VoiceStudio**. O servidor pode continuar usando CPU/RAM.
- A primeira síntese explícita pode carregar/baixar pesos por iniciativa do
  VoiceStudio. Prepare-os no aplicativo antes de esperar funcionamento offline.
- O computador auditado tem i5-10310U e Intel UHD, sem GPU NVIDIA identificada.
  Não há medição de velocidade OmniVoice neste hardware. CPU pode ser lenta e
  competir com o Ollama; o timeout configurável não é promessa de latência.

## Diagnóstico da espera prolongada

Na consulta somente de leitura desta revisão, a API local respondeu e informou
OmniVoice ativo com roteamento **`cpu_only`**. Uma consulta a `/model/status`
retornou `idle`, `loaded=false`, `loading=false`, sem erro atual. Isso é uma
fotografia daquele momento: disponível/instalado não significa pesos carregados.

A classificação de 600 linhas recentes de log encontrou referências a timeout
no carregamento e na geração, além de Hugging Face/download. Não foram copiados
textos, perfis ou logs brutos para este guia. Essas contagens são indicadores,
não prova de qual requisição causou a espera relatada. Não houve nova síntese
pesada, encerramento de processo ou alteração do VoiceStudio instalado.

No código instalado, o teto base de geração CPU é 600 s e o carregamento tem teto
padrão de 1200 s, com regras próprias de progresso/fila. Portanto, esperar 700 s
na interface não demonstra que o modelo esteja pronto nem que o Jarvis seja a
origem da demora. Aumentar o timeout do Jarvis não prepara os pesos nem torna a
CPU mais rápida. Este computador tem i5-10310U (4 núcleos/8 threads) e 23,61 GiB
de RAM; OmniVoice e Ollama podem disputar esses recursos.

Para isolar o problema, termine/cancele a geração pelo próprio VoiceStudio e
confira seu painel de modelos: download completo, OmniVoice selecionado, modelo
carregado e perfil preparado. Se persistir, examine o erro específico de
carregamento nos logs do aplicativo, sem divulgar chaves ou conteúdo pessoal.
Não dispare várias tentativas simultâneas; cancelar no Jarvis não garante parar
as anteriores no servidor. Piper continua sendo uma alternativa **manual** para
uso local leve; não é aplicado como fallback.

## Português e etapas de latência local

O prompt local agora reforça português brasileiro por padrão, respeitando o
idioma do perfil e pedidos explícitos atuais. Um lembrete transitório é aplicado
em cada rodada, depois do histórico/RAG, sem alterar ou traduzir automaticamente
a resposta. Isso melhora a instrução, mas não garante aderência de qualquer
modelo. Não foram reduzidos silenciosamente memória, ferramentas ou contexto.

O status distingue **geração do texto**, **síntese** e **primeiro áudio**. As
métricas usam tempo monotônico, sem conteúdo de prompt/resposta. O tempo de
síntese inclui o consumidor/reprodução; `audio_delivery_ms` identifica essa
espera separadamente. Não há nova medição de tokens/s ou promessa de aceleração
neste i5: os testes são contratuais, não inferência real.

## Evidências e o que ainda depende da sua instalação

Os testes do novo provedor usam HTTP simulado (`httpx.MockTransport`), WAVs
sintéticos e cancelamento real de tarefas. Testes de integração constroem App/Tk
real com bancos temporários, capturam a configuração do runtime e bloqueiam
rede/hardware; a UI também é validada em 640×480 com escala Tk 2.0. Eles verificam
seleção explícita, falhas sem fallback, rollback de gravação, ciclo de vida e
limpeza, não qualidade de voz nem desempenho.

Execute `C:\Python314\python.exe -B tools\validate_voicestudio.py` para gerar o
recibo separado [VALIDACAO_VOICESTUDIO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_VOICESTUDIO.json>), sem
sobrescrever os relatórios históricos. Este incremento não comprova ainda
síntese OmniVoice real, instalação completa, perfil autorizado, alto-falantes,
microfone, Gemini ou funcionamento totalmente offline do aplicativo externo.

### Resultado desta integração

[VALIDACAO_VOICESTUDIO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_VOICESTUDIO.json>) registrou **271 testes
aprovados em 99,923 s**, em 18 suítes focadas; 164 fontes Python analisadas sem
erro sintático, hashes de fontes idênticos antes/depois e nenhum erro Tk ou
exceção não tratável detectado. Tempo total do validador: 116,974 s.

A primeira execução revelou dois problemas de fixtures novos (descoberta de voz
Piper dependente da ordem de imports e criação do event loop Windows dentro do
bloqueio de sockets) e três mocks legados de áudio sem o argumento `on_level`.
Foram corrigidos nos testes, mantendo os bloqueios de rede e as verificações de
limpeza. A execução serial final acima passou. Não é uma aprovação da suíte
inteira do projeto e não inclui inferência VoiceStudio real.

### Correção posterior do salvamento

[VALIDACAO_VOZ_SALVAMENTO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_VOZ_SALVAMENTO.json>) registrou **276 testes
aprovados em 197,372 s**, nas 18 suítes focadas, com 164 fontes sem erro sintático,
hashes inalterados e sem erro Tk/exceção não tratável detectado (206,490 s totais).
Inclui App/Tk real com dados temporários: sessão aberta recusa sem gravar, após
encerrar salva, campos inválidos têm explicação segura, falha de disco restaura o
motor anterior e fechar o App com timer pendente de um diálogo não apaga o comando
Tcl duas vezes. Uma execução preliminar expôs esse último defeito; ele foi corrigido
e coberto por teste dedicado, sem remover verificações de limpeza.
Não houve acesso a perfis pessoais, teste do servidor VoiceStudio ou síntese real.

### Saída Econômico/Live e métricas locais

[VALIDACAO_VOZ_ROTAS.json](<archive/cleanup_2026_11_13/history/VALIDACAO_VOZ_ROTAS.json>) registrou **390 testes
aprovados em 65,491 s**, em 23 suítes focadas, 169 fontes sem erro sintático,
hashes inalterados e nenhum erro Tk/exceção não tratável detectado (71,370 s
no total). Inclui App/Tk com dados temporários, Live simulado, filas limitadas,
proveniência de eventos, cancelamento durante síntese/reprodução/shutdown,
limite da frase inteira, português por rodada e métricas de latência sem conteúdo.

A primeira execução teve uma falha: um teste antigo ainda exigia a instrução
ultrapassada de que Live não era afetado. O contrato de ajuda foi atualizado para
exigir saída externa, espera de transcrição e aviso de cobrança; a execução final
passou. Testes novos também detectaram cancelamento prematuro do shutdown e uma
queda indevida para Edge em resposta falada forçada; ambos foram corrigidos e
cobertos por regressão. Não houve síntese real OmniVoice, chamada Gemini, medição
de velocidade do modelo ou teste de áudio físico nesta revisão. O diagnóstico
HTTP do servidor existente foi somente leitura e separado desses testes.

Reproduza com `C:\Python314\python.exe -B tools\validate_voice_routes.py`.

### Ajuste de esforço e progresso por trecho

[VALIDACAO_VOZ_LATENCIA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_VOZ_LATENCIA.json>) registrou **396 testes
aprovados em 59,596 s**, 23 suítes focadas, 169 fontes sem erro sintático e hashes
inalterados, sem erro Tk/exceção não tratável detectado (65,775 s totais). Inclui
`num_step` estrito e congelado no POST simulado, formulário real com rolagem, três
trechos reproduzidos em ordem e expiração simulada após um de dois trechos com
aviso de fala parcial e texto preservado. Uma execução preliminar falhou apenas
na asserção que exigia a mensagem genérica antiga; ela foi atualizada para exigir
a categoria segura de falha, sem relaxar contagem, ausência de retry ou limpeza.

Não é medição de velocidade OmniVoice nem prova da causa da execução pessoal que
levou 170 s. Nenhuma nova geração real foi iniciada e as preferências pessoais
foram mantidas; o usuário precisa selecionar 8 etapas no formulário para testar.
A opção existe também na rota local, enquanto a contagem de trechos do gerenciador
`SelectedSpeech` descrita aqui pertence à saída externa Econômico/Live.

Reproduza sem sobrescrever o relatório histórico de rotas:

```powershell
C:\Python314\python.exe -B -c "import sys; from pathlib import Path; sys.path.insert(0,str(Path('tools').resolve())); import validate_voice_routes as v; v.validator.REPORT=v.ROOT/'VALIDACAO_VOZ_LATENCIA.json'; raise SystemExit(v.validator.main())"
```

## Referências auditadas

- [VoiceStudio](https://github.com/debpalash/VoiceStudio).
- [API e plataforma de fala, commit auditado](https://github.com/debpalash/VoiceStudio/blob/f60039917b173b75d34b0e58e800669033a34385/docs/speech-platform.md).
- [Roteamento da API compatível](https://github.com/debpalash/VoiceStudio/blob/f60039917b173b75d34b0e58e800669033a34385/backend/api/routers/openai_compat.py).
- [Metadados dos motores](https://github.com/debpalash/VoiceStudio/blob/f60039917b173b75d34b0e58e800669033a34385/backend/api/routers/engines.py).
