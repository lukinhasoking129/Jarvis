// Seção "Aparência" da tela de Configurações (central_settings.js).
// Tudo aqui é o Personalizar (central_appearance.js): logo, cor do logo, paletas, cores e "Reduzir
// movimento". Salva pelo comando appearance, por logo_reset e por /api/logo; nada passa pelo esquema.
import { lookExtra } from '/central_appearance.js';

export default {
  id: 'aparencia',
  title: 'Aparência',
  description: 'Logo, cores do destaque, do fundo e do núcleo, e as paletas prontas.',
  // Uma cópia da parte por seção: o estado da montagem fica nela.
  extras: [{ ...lookExtra }],
};
