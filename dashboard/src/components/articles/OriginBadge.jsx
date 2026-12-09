import { useTranslation } from 'react-i18next';
import { FileText, Rss } from 'lucide-react';

/** How an article first arrived (GET /api/articles' `origin`): an uploaded
 *  or imported document, or online collection. Nothing for a row without it. */
export default function OriginBadge({ origin }) {
  const { t } = useTranslation('articles');
  if (origin !== 'document' && origin !== 'collected') return null;
  const Icon = origin === 'collected' ? Rss : FileText;
  return (
    <span className={`panel-chip article-origin article-origin-${origin}`} title={t(`origin.hints.${origin}`)}>
      <Icon size={12} aria-hidden="true" /> {t(`origin.values.${origin}`)}
    </span>
  );
}
