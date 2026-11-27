// Decode the primary photo off the UI thread. Only the small square crosses back to the page.
importScripts('libheif.js');
self.onmessage = async ({ data: file }) => {
  try {
    const reader = new FileReaderSync();
    const codec = await libheif();
    const pictures = new codec.HeifDecoder().decode(new Uint8Array(reader.readAsArrayBuffer(file)));
    const picture = pictures.find(p => p.is_primary()) || pictures[0];
    if (!picture) throw new Error('无法读取照片。');
    const width = picture.get_width(), height = picture.get_height();
    if (width < 1 || height < 1 || width * height > 64e6) throw new Error('照片尺寸超出限制，请选择 6400 万像素以内的图片。');
    const frame = { width, height, data: new Uint8ClampedArray(width * height * 4) };
    const decoded = await new Promise(resolve => picture.display(frame, resolve));
    if (!decoded) throw new Error('无法读取照片。');
    const size = 128, side = Math.min(width, height), left = (width - side) / 2, top = (height - side) / 2;
    const pixels = new Uint8ClampedArray(size * size * 4);
    const samples = Math.max(1, Math.min(8, Math.floor(side / size)));
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
      let r = 0, g = 0, b = 0, a = 0;
      for (let j = 0; j < samples; j++) for (let i = 0; i < samples; i++) {
        const sy = Math.floor(top + (y + (j + 0.5) / samples) * side / size);
        const sx = Math.floor(left + (x + (i + 0.5) / samples) * side / size);
        const n = 4 * (sy * width + sx), opacity = decoded.data[n + 3];
        r += decoded.data[n] * opacity; g += decoded.data[n + 1] * opacity;
        b += decoded.data[n + 2] * opacity; a += opacity;
      }
      const n = 4 * (y * size + x);
      if (a) { pixels[n] = r / a; pixels[n + 1] = g / a; pixels[n + 2] = b / a; }
      pixels[n + 3] = a / (samples * samples);
    }
    self.postMessage({ pixels }, [pixels.buffer]);
  } catch (error) {
    self.postMessage({ error: error.message || '无法读取照片。' });
  }
};
