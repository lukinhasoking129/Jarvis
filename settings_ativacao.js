// Seção "Ativação por voz" da tela de Configurações (central_settings.js).
// Uma linha por opção, no formato fixo. A chave, a seção e o rótulo precisam bater com
// settings_schema.py: tests/test_central_settings_web.py confere por regex.
export default {
  id: 'ativacao',
  title: 'Ativação por voz',
  description: 'Chamar o assistente pelo nome, sem tocar no teclado.',
  rows: [
    { key: 'local_wake_enabled', kind: 'bool', label: 'Ativar pela voz, chamando pelo nome', keywords: ['nome', 'palavra', 'microfone', 'escuta', 'chamar', 'ouvir'], hint: 'O microfone fica ouvindo só no computador, para reconhecer o nome.' },
    { key: 'wake_word_enabled', kind: 'bool', label: 'No modo ao vivo, responder só quando chamarem pelo nome', keywords: ['ao vivo', 'live', 'nome', 'ambiente', 'responder'], hint: 'Conversas ao redor não disparam respostas.' },
  ],
  groups: [
    { title: 'Chamar pelo nome', keys: ['local_wake_enabled', 'wake_word_enabled'] },
  ],
  // Blocos que não são opções: gravar o nome (mesmo bloco do Personalizar).
  extras: ['wake'],
};
