/** Client-side checks before an upload. The server repeats every check; these only give the student an immediate, specific message. */
export const ALLOWED_TYPES = ['image/jpeg', 'image/png'];
export const ALLOWED_EXT = /\.(jpe?g|png)$/i;

/** Pixel size of an image file, or null if the browser cannot decode it here (the server then decides). */
export async function readSize(file: File): Promise<{ width: number; height: number } | null> {
  try {
    if (typeof createImageBitmap === 'function') {
      const b = await createImageBitmap(file);
      const out = { width: b.width, height: b.height };
      b.close?.();
      return out;
    }
  } catch { /* fall through to <img> */ }
  return new Promise(resolve => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    const done = (v: { width: number; height: number } | null) => { URL.revokeObjectURL(url); resolve(v); };
    img.onload = () => done({ width: img.naturalWidth, height: img.naturalHeight });
    img.onerror = () => done(null);
    img.src = url;
  });
}

export interface CheckLimits { maxMb: number; minSide: number }

/** Returns an error message, or '' when the file may be uploaded. */
export async function checkImage(file: File, lim: CheckLimits): Promise<string> {
  if (!ALLOWED_TYPES.includes(file.type) || !ALLOWED_EXT.test(file.name)) return `${file.name}: only JPEG and PNG photographs are accepted.`;
  if (file.size === 0) return `${file.name}: the file is empty.`;
  if (file.size > lim.maxMb * 1024 * 1024) return `${file.name}: the file is ${(file.size / 1048576).toFixed(1)} MB. The limit is ${lim.maxMb} MB.`;
  const dim = await readSize(file);
  if (dim && Math.min(dim.width, dim.height) < lim.minSide) return `${file.name}: the image is too small (${dim.width} x ${dim.height} pixels). The short side must be at least ${lim.minSide} pixels so that labels and damage can be read.`;
  return '';
}
