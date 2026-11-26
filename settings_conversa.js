// Seção "Conversa e modelo" da tela de Configurações (central_settings.js).
// Uma linha por opção, no formato fixo. A chave, a seção e o rótulo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex.
// A troca de modo na hora fica na barra da conversa; aqui é só o modo padrão ao abrir.
export default {
  id: 'conversa',
  title: 'Conversa e modelo',
  description: 'Modo padrão ao abrir e o modelo local.',
  rows: [
    { key: 'conversation_mode', kind: 'choice', label: 'Modo padrão ao abrir', keywords: ['modo', 'conversa', 'ao vivo', 'local', 'econômico', 'padrão'], hint: 'Vale na próxima vez que o programa abrir. Para trocar na hora, use a barra da conversa.' },
  ],
  // Rótulos de cada valor das escolhas; a ordem aqui é a ordem da lista.
  choices: {
    conversation_mode: [['economico', 'Econômico'], ['ao_vivo', 'Ao vivo'], ['local', 'Local']],
  },
  groups: [
    { title: 'Ao abrir', keys: ['conversation_mode'] },
  ],
  blocks: [
    { group: 'model_profile', title: 'Modelo da conversa', collapsed: true, keywords: ['modelo', 'nuvem', 'local', 'endereço', 'ollama', 'lmstudio'], applyLabel: 'Aplicar',
      fields: [
        { name: 'preset', kind: 'choice', label: 'Serviço ou programa', hint: 'Os de nuvem enviam o texto das conversas para fora do computador.',
          choices: [
            { value: 'ollama', label: 'Ollama (no seu computador)' },
            { value: 'lmstudio', label: 'LM Studio (no seu computador)' },
            { value: 'llamacpp', label: 'llama.cpp (no seu computador)' },
            { value: 'vllm', label: 'vLLM (no seu computador)' },
            { value: 'openai', label: 'OpenAI (nuvem)' },
            { value: 'groq', label: 'Groq (nuvem)' },
            { value: 'deepseek', label: 'DeepSeek (nuvem)' },
            { value: 'mistral', label: 'Mistral (nuvem)' },
            { value: 'xai', label: 'xAI (nuvem)' },
            { value: 'openrouter', label: 'OpenRouter (nuvem)' },
          ] },
        { name: 'model', kind: 'text', label: 'Nome do modelo', maxLength: 512, hint: 'Ex.: llama3 ou qwen2.5:7b.' },
        { name: 'base_url', kind: 'text', label: 'Endereço do serviço', maxLength: 2048, hint: 'Ex.: http://127.0.0.1:11434 para o Ollama.' },
        { name: 'api_key_env', kind: 'text', label: 'Nome da variável da chave', maxLength: 128, hint: 'Só o nome da variável de ambiente. A chave em si nunca aparece aqui.' },
        { name: 'native_api', kind: 'bool', label: 'Usar a API nativa do serviço' },
        { name: 'allow_cloud', kind: 'bool', label: 'Permitir serviço remoto ou pago', hint: 'Ligado, o texto das conversas vai para esse serviço. Pede confirmação ao salvar.' },
      ] },
  ],
  actions: [
    { action: 'pipeline_test', label: 'Testar modelo local', keywords: ['modelo', 'teste', 'local', 'pipeline'] },
  ],
  info: [
    { from: 'responding.modo', label: 'Quem está respondendo agora', keywords: ['modo', 'respondendo'] },
    { from: 'responding.provedor', label: 'Provedor atual', keywords: ['provedor', 'conexão'] },
    { from: 'local_loaded', label: 'Modelo local carregado', keywords: ['modelo', 'local', 'carregado'] },
  ],
};
