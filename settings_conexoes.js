// Seção "Conexões e contas" da tela de Configurações (central_settings.js).
// Sem campo de chave de API aqui: a chave pela web só entra no Lote E (protegida pelo Windows).
// A chave aparece só como texto de origem (info). O caminho do JSON nunca vai para a tela.
export default {
  id: 'conexoes',
  title: 'Conexões e contas',
  description: 'Gemini, Vertex, chave de API e a conta Google.',
  blocks: [
    { group: 'connection', title: 'Provedor e conta', collapsed: true, keywords: ['provedor', 'vertex', 'gemini', 'projeto', 'conexão', 'autenticação'], applyLabel: 'Salvar conexão',
      fields: [
        { name: 'mode', kind: 'choice', label: 'Provedor', hint: 'Vertex usa o projeto do Google Cloud. Gemini usa a chave de API (ainda não dá para digitar pela web).',
          choices: [
            { value: 'vertex', label: 'Vertex AI (projeto Google Cloud)' },
            { value: 'vertex_express', label: 'Vertex AI Express (chave de API)' },
            { value: 'gemini', label: 'Gemini API (Google AI Studio)' },
          ] },
        { name: 'project', kind: 'text', label: 'ID do projeto Google Cloud', maxLength: 30, hint: 'Só no Vertex. Use o ID, não o nome de exibição.' },
        { name: 'auth_mode', kind: 'choice', label: 'Autenticação do Vertex', hint: 'Conta Google (ADC) usa o seu login local. Arquivo JSON usa a conta de serviço escolhida abaixo.',
          choices: [
            { value: 'adc', label: 'Conta Google (ADC)' },
            { value: 'service_account', label: 'Arquivo JSON de conta de serviço' },
          ] },
      ] },
  ],
  actions: [
    { action: 'pick_credentials', label: 'Escolher arquivo de credencial…', keywords: ['credencial', 'json', 'conta de serviço', 'arquivo'] },
    { action: 'google_connect', label: 'Conectar conta Google…', keywords: ['google', 'agenda', 'gmail', 'autorizar', 'escopo'],
      input: { kind: 'choice', label: 'O que liberar na conta Google', choices: [
        { value: 'leitura', label: 'Só leitura' },
        { value: 'agenda', label: 'Leitura e escrita na Agenda' },
        { value: 'gmail', label: 'Leitura e escrita no Gmail' },
        { value: 'agenda_gmail', label: 'Leitura e escrita nos dois' },
      ] } },
    { action: 'google_disconnect', label: 'Desconectar token local', keywords: ['google', 'desconectar', 'apagar', 'token'] },
  ],
  info: [
    { from: 'api_key_label', label: 'Chave de API', keywords: ['chave', 'api'] },
    { from: 'google.connected', label: 'Conta Google conectada', keywords: ['google', 'conta', 'conectada'] },
    { from: 'google.write', label: 'Escrita autorizada', keywords: ['google', 'escrita', 'agenda', 'gmail'] },
    { from: 'google.busy', label: 'Operação Google em andamento', keywords: ['google', 'andamento'] },
    { from: 'google.last', label: 'Última mensagem do Google', keywords: ['google', 'mensagem'] },
  ],
};
