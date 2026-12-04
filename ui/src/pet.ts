import { type Key } from './i18n';

const key = 'hud.pet', limit = 7400;
const raster = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/;
export function validPet(url: string | null): boolean {
  return !!url && url.length <= limit && raster.test(url);
}
export function loadPet() {
  try {
    const url = localStorage.getItem(key);
    return validPet(url) ? url : null;
  } catch { return null; } // Hosts may disable storage entirely.
}
export function savePet(url: string | null): Key | '' {
  if (url !== null && !validPet(url)) throw Error('Invalid sticker');
  try {
    if (url) localStorage.setItem(key, url);
    else localStorage.removeItem(key);
    return '';
  } catch { return 'petStorage'; }
}
export async function makePet(file: File): Promise<string> {
  const bitmap = await createImageBitmap(file);
  try {
    const crop = Math.min(bitmap.width, bitmap.height);
    const canvas = document.createElement('canvas');
    for (const size of [96, 80]) {
      canvas.width = canvas.height = size;
      const ctx = canvas.getContext('2d')!;
      ctx.scale(size / 96, size / 96);
      for (const [inset, bottom, color] of [[1, 95, '#ba8967'], [1, 93, 'white'], [4, 90, 'white']] as const) {
        ctx.beginPath();
        ctx.roundRect(inset, inset, 96 - inset * 2, bottom - inset, 23 - inset);
        ctx.fillStyle = color;
        ctx.fill();
      }
      ctx.clip();
      const x = (bitmap.width - crop) / 2, y = (bitmap.height - crop) / 2;
      ctx.drawImage(bitmap, x, y, crop, crop, 4, 3, 88, 88);
      for (const quality of [.88, .65, .45]) {
        const webp = canvas.toDataURL('image/webp', quality);
        if (validPet(webp)) return webp;
        // WebKit may only encode PNG/JPEG. The SVG clips JPEG's opaque corners.
        const jpeg = canvas.toDataURL('image/jpeg', quality);
        if (validPet(jpeg)) return jpeg;
        if (webp.startsWith('data:image/png;') && jpeg.startsWith('data:image/png;')) break;
      }
      if (size === 80) {
        // PNG-only hosts can still keep a detailed photo as a compact pixel-art sticker.
        const tile = document.createElement('canvas');
        for (const pixels of [28, 20]) {
          tile.width = tile.height = pixels;
          tile.getContext('2d')!.drawImage(bitmap, x, y, crop, crop, 0, 0, pixels, pixels);
          ctx.imageSmoothingEnabled = false;
          ctx.fillRect(4, 3, 88, 88);
          ctx.drawImage(tile, 4, 3, 88, 88);
          const png = canvas.toDataURL('image/png');
          if (validPet(png)) return png;
        }
      }
    }
    throw Error('Sticker exceeds storage limit');
  } finally { bitmap.close(); }
}
