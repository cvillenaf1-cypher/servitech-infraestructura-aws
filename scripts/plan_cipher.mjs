// Formato: IV aleatorio (12 bytes), texto cifrado y etiqueta GCM (16 bytes).
// El llamador mantiene el destino de descifrado privado hasta autenticarlo.
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import { createReadStream, createWriteStream } from 'node:fs';
import { appendFile, open, writeFile } from 'node:fs/promises';
import { pipeline } from 'node:stream/promises';

const [operation, source, destination] = process.argv.slice(2);
const secret = process.env.TF_PLAN_ENCRYPTION_KEY ?? '';
if (!/^[a-fA-F0-9]{64}$/.test(secret) || secret.length !== 64) {
  console.error('TF_PLAN_ENCRYPTION_KEY debe contener 32 bytes hexadecimales.');
  process.exit(1);
}
const key = Buffer.from(secret, 'hex');
process.umask(0o077);
try {
  if (operation === 'seal') {
    const iv = randomBytes(12);
    const cipher = createCipheriv('aes-256-gcm', key, iv);
    await writeFile(destination, iv, { flag: 'wx', mode: 0o600 });
    await pipeline(createReadStream(source), cipher, createWriteStream(destination, { flags: 'a' }));
    await appendFile(destination, cipher.getAuthTag());
  } else if (operation === 'restore') {
    const input = await open(source, 'r');
    try {
      const { size } = await input.stat();
      if (size <= 28) throw new Error();
      const iv = Buffer.alloc(12);
      const tag = Buffer.alloc(16);
      await input.read(iv, 0, 12, 0);
      await input.read(tag, 0, 16, size - 16);
      const decipher = createDecipheriv('aes-256-gcm', key, iv, { authTagLength: 16 });
      decipher.setAuthTag(tag);
      await pipeline(createReadStream(source, { start: 12, end: size - 17 }), decipher,
        createWriteStream(destination, { flags: 'wx', mode: 0o600 }));
    } finally {
      await input.close();
    }
  } else {
    throw new Error();
  }
} catch {
  console.error(operation === 'restore' ? 'Fallo la autenticacion AES-256-GCM del artefacto.' :
    'Fallo el cifrado del paquete privado.');
  process.exitCode = 1;
} finally {
  key.fill(0);
}
