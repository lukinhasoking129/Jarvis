// Seção "Conexões e contas" da tela de Configurações (central_settings.js).
// A chave de API é digitada aqui e salva protegida pelo Windows. Depois de salva, a tela mostra só a origem (info).
// O caminho do JSON nunca vai para a tela.
export default {
  id: 'conexoes',
  title: 'Conexões e contas',
  description: 'Gemini, Vertex, chave de API e a conta Google.',
  blocks: [
    { group: 'connection', title: 'Provedor e conta', collapsed: true, keywords: ['provedor', 'vertex', 'gemini', 'projeto', 'conexão', 'autenticação'], applyLabel: 'Salvar conexão',
      fields: [
        { name: 'mode', kind: 'choice', label: 'Provedor', hint: 'Vertex usa o projeto do Google Cloud. Gemini e Vertex Express usam a chave de API.',
          choices: [
            { value: 'vertex', label: 'Vertex AI (projeto Google Cloud)' },
            { value: 'vertex_express', label: 'Vertex AI Express (chave de API)' },
            { value: 'gemini', label: 'Gemini API (Google AI Studio)' },
          ] },
        { name: 'project', kind: 'text', label: 'ID do projeto Google Cloud', maxLength: 30, hint: 'Só no Vertex. Use o ID, não o nome de exibição.' },
        { name: 'api_key', kind: 'text', label: 'Chave de API', secret: true, maxLength: 512, hint: 'Só no Gemini e no Vertex Express. Deixe em branco para manter a chave atual. Ela é salva ao clicar em Salvar conexão.' },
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
    { action: 'google_client_replace', label: 'Escolher outro arquivo do cliente…', keywords: ['google', 'cliente', 'oauth', 'arquivo', 'trocar'] },
    { action: 'google_disconnect', label: 'Desconectar token local', keywords: ['google', 'desconectar', 'apagar', 'token'] },
    { action: 'saved_key_delete', label: 'Apagar chave salva', keywords: ['chave', 'api', 'apagar', 'salva', 'protegida'] },
  ],
  info: [
    { from: 'api_key_label', label: 'Chave de API', keywords: ['chave', 'api'] },
    { from: 'api_key_aviso', label: 'Proteção da chave', keywords: ['chave', 'protegida', 'segurança'] },
    { from: 'google.connected', label: 'Conta Google conectada', keywords: ['google', 'conta', 'conectada'] },
    { from: 'google.aviso', label: 'Aviso da conta Google', keywords: ['google', 'aviso', 'reconectar'] },
    { from: 'google.cliente', label: 'Arquivo do cliente Google', keywords: ['google', 'cliente', 'oauth', 'arquivo'] },
    { from: 'google_ajuda', label: 'Como conectar o Google', keywords: ['google', 'conectar', 'cliente', 'login'] },
    { from: 'google.write', label: 'Escrita autorizada', keywords: ['google', 'escrita', 'agenda', 'gmail'] },
    { from: 'google.busy', label: 'Operação Google em andamento', keywords: ['google', 'andamento'] },
    { from: 'google.last', label: 'Última mensagem do Google', keywords: ['google', 'mensagem'] },
  ],
};
