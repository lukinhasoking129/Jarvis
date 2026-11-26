// Seção "Você e o assistente" da tela de Configurações (central_settings.js).
// Os nomes e a ativação por voz são do Personalizar (central_appearance.js, extra) e salvam pelo comando
// appearance. A personalidade e a cidade do clima são do esquema: settings_voce.py responde, e
// tests/test_central_settings_web.py confere grupo, campos, maxLength e ações contra settings_schema.py.
import { namesExtra, cityExtra } from '/central_appearance.js';

export default {
  id: 'voce',
  title: 'Você e o assistente',
  description: 'Nome do assistente, seu nome, personalidade e sua cidade.',
  blocks: [
    { group: 'personality', title: 'Personalidade', collapsed: true, keywords: ['perfil', 'jeito', 'estilo', 'falar'], applyLabel: 'Aplicar',
      fields: [
        { name: 'idioma', kind: 'text', label: 'Idioma das respostas', maxLength: 80, hint: 'Por exemplo: Português do Brasil.' },
        { name: 'tom', kind: 'text', label: 'Jeito de falar', maxLength: 240, hint: 'Por exemplo: calmo, respeitoso e objetivo.' },
        { name: 'detalhe', kind: 'text', label: 'Tamanho das respostas', maxLength: 240, hint: 'Curtas ou longas, e quando aprofundar.' },
        { name: 'diretrizes', kind: 'text', label: 'Regras que o assistente segue', multiline: true, maxLength: 1200, keywords: ['diretrizes'] },
        { name: 'finalidade', kind: 'text', label: 'Para que o assistente serve', multiline: true, maxLength: 1000, keywords: ['finalidade', 'objetivo'] },
      ] },
  ],
  actions: [
    { action: 'personality_reset', label: 'Restaurar a personalidade padrão', keywords: ['personalidade', 'perfil', 'padrão'] },
    { action: 'weather_city_search', label: 'Buscar', keywords: ['cidade', 'clima', 'tempo', 'lugar'],
      input: { kind: 'text', label: 'Nome da sua cidade', placeholder: 'ex.: Campinas', maxLength: 100 } },
  ],
  info: [
    { from: 'city.label', label: 'Cidade do clima', keywords: ['cidade', 'clima', 'tempo', 'lugar'] },
  ],
  lists: [
    { from: 'city_results', title: 'Cidades encontradas', keywords: ['cidade', 'clima'], empty: 'Busque pelo nome para ver as cidades aqui.',
      itemActions: [{ action: 'weather_city_choose', label: 'Usar esta' }] },
  ],
  // Uma cópia de cada parte por seção: o estado da montagem fica nela.
  extras: [{ ...namesExtra }, { ...cityExtra }],
  // Nomes primeiro; depois a personalidade com o botão de restaurar; por fim a cidade (aviso, atual, busca, lista).
  order: ['extra:0', 'block:personality', 'actions:personality_reset', 'extra:1', 'info', 'actions:weather_city_search', 'list:city_results'],
};
