"""Create a local .env with unique secrets. Never overwrite an existing configuration."""
from pathlib import Path
import secrets

root = Path(__file__).resolve().parent.parent
out = root / '.env'
if out.exists():
    print('.env already exists; left unchanged.')
else:
    text = (root / '.env.example').read_text(encoding='utf-8')
    text = text.replace('replace-with-a-new-long-random-secret-shared-across-services', secrets.token_urlsafe(48))
    text = text.replace('replace-with-another-secret-for-internal-a2a-calls', secrets.token_urlsafe(48))
    out.write_text(text, encoding='utf-8')
    print('Created .env with unique local secrets. Keep it private; do not commit it.')
