// Seção "Voz e áudio" da tela de Configurações (central_settings.js).
// Uma linha por opção, no formato fixo. A chave, a seção, o rótulo e o tipo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex.
// Listas (microfones, alto-falantes, idiomas, vozes) e a leitura vêm de section_data (settings_voz.py).
export default {
  id: 'voz',
  title: 'Voz e áudio',
  description: 'Microfone, alto-falante, idioma e a voz do assistente.',
  rows: [
    { key: 'device', kind: 'integer', label: 'Microfone', keywords: ['microfone', 'entrada', 'mic', 'ouvir', 'gravar'], hint: 'Escolha o microfone que o assistente usa para ouvir. Se o salvo sumir, aparece como indisponível.', choicesFrom: 'devices.input', empty: 'Nenhum microfone encontrado. Use Atualizar lista.' },
    { key: 'output_device', kind: 'integer', label: 'Alto-falante', keywords: ['alto-falante', 'saída', 'som', 'caixa', 'fone'], hint: 'Vale em todos os modos. Se o salvo sumir, aparece como indisponível.', choicesFrom: 'devices.output', empty: 'Nenhum alto-falante encontrado. Use Atualizar lista.' },
    { key: 'speak_enabled', kind: 'bool', label: 'Ler as respostas em voz alta', keywords: ['voz', 'falar', 'resposta', 'ler', 'áudio'], hint: 'Desligado, as respostas aparecem só escritas.' },
    { key: 'voice_volume', kind: 'number', label: 'Volume da voz', keywords: ['volume', 'alto', 'baixo', 'mudo', 'som'], hint: 'De 0 (mudo) a 1 (máximo). Vale em todos os modos.', min: 0, max: 1, step: 0.05 },
    { key: 'language', kind: 'text', label: 'Idioma do reconhecimento', keywords: ['idioma', 'língua', 'reconhecimento', 'português'], hint: 'Idioma em que o assistente entende você. Detectar automaticamente tenta adivinhar.', choicesFrom: 'languages' },
    { key: 'tts_backend', kind: 'choice', label: 'Motor de voz', keywords: ['motor', 'voz', 'piper', 'voicestudio', 'omnivoice', 'antônio', 'microsoft'], hint: 'Piper fala no computador, sem internet. Antônio manda o texto das respostas à Microsoft e vale nas conversas por texto; no modo local, fala o Piper. VoiceStudio usa o serviço configurado abaixo.' },
    { key: 'piper_voice', kind: 'text', label: 'Voz Piper', keywords: ['voz', 'piper', 'timbre', 'idioma'], hint: 'Vale na próxima conversa. Automática escolhe pelo idioma.', choicesFrom: 'piper_voices' },
    { key: 'live_voice', kind: 'choice', label: 'Voz do modo ao vivo', keywords: ['ao vivo', 'voz', 'timbre', 'live'], hint: 'Voz usada no modo ao vivo. Vale na próxima conversa.' },
    { key: 'silence_seconds', kind: 'number', label: 'Pausa para encerrar a fala (segundos)', keywords: ['pausa', 'silêncio', 'fala', 'encerrar'], hint: 'De 0,8 a 2,5. Quanto de silêncio o assistente espera antes de entender que você terminou.', min: 0.8, max: 2.5, step: 0.1 },
  ],
  choices: {
    tts_backend: [['piper', 'Piper (no computador)'], ['antonio', 'Antônio (internet, Microsoft)'], ['voicestudio', 'VoiceStudio']],
    live_voice: [['Gacrux', 'Gacrux (madura e natural, padrão)'], ['Charon', 'Charon (informativa)'], ['Orus', 'Orus (firme)'], ['Algieba', 'Algieba (suave)']],
  },
  groups: [
    { title: 'Microfone e alto-falante', keys: ['device', 'output_device', 'speak_enabled', 'voice_volume'] },
    { title: 'Idioma e vozes', keys: ['language', 'tts_backend', 'piper_voice', 'live_voice', 'silence_seconds'] },
  ],
  blocks: [
    { group: 'voicestudio', title: 'VoiceStudio / OmniVoice', collapsed: true, keywords: ['voicestudio', 'omnivoice', 'serviço', 'voz'], applyLabel: 'Aplicar',
      fields: [
        { name: 'base_url', kind: 'text', label: 'Endereço do serviço', maxLength: 64, hint: 'Por exemplo http://127.0.0.1:3900.' },
        { name: 'profile_id', kind: 'text', label: 'Perfil de voz', maxLength: 64, hint: 'Deixe vazio se não usar perfil.' },
        { name: 'language', kind: 'text', label: 'Idioma da fala no VoiceStudio', maxLength: 32 },
        { name: 'timeout_seconds', kind: 'number', label: 'Tempo limite (segundos)', min: 1, max: 600 },
        { name: 'num_step', kind: 'integer', label: 'Passos de geração', min: 1, max: 32 },
        { name: 'api_key_env', kind: 'text', label: 'Nome da variável com a chave', maxLength: 128, hint: 'Só o nome da variável de ambiente. A chave em si não aparece aqui.' },
      ] },
  ],
  actions: [
    { action: 'devices_refresh', label: 'Atualizar lista', keywords: ['microfone', 'alto-falante', 'lista', 'atualizar', 'dispositivos'] },
    { action: 'voice_test', label: 'Testar voz', keywords: ['voz', 'testar', 'alto-falante', 'som'] },
    { action: 'mic_test', label: 'Testar microfone', keywords: ['microfone', 'testar', 'nível', 'mic'] },
  ],
  info: [
    { from: 'mic_level', label: 'Último teste do microfone (%)', keywords: ['microfone', 'nível'] },
  ],
};
