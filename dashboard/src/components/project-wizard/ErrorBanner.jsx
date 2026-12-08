export default function ErrorBanner({ message }) {
  if (!message) return null;
  return (
    <div
      style={{
        padding: '12px 14px',
        borderRadius: 14,
        background: 'var(--negative-tint)',
        border: '1px solid var(--negative-rule)',
        color: 'var(--negative)',
        fontSize: '0.84rem',
        lineHeight: 1.5,
      }}
    >
      {message}
    </div>
  );
}
