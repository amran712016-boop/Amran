package app.hatif.jadid;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;

/** The first screen's picture: the user's phone in outline, and the new phone inside it, already lit. */
final class PhonePicture extends Drawable {
    private static final int[] APPS = {0xFFE39A64, 0xFF74B7A2, 0xFFF1D7A8, 0xFF7FA8D8, 0xFFD98B8B, 0xFFA9C98B, 0xFFFFFFFF, 0xFFB59AD6};
    private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float least;

    /** @param least the height below which it is left out rather than drawn too small to make out */
    PhonePicture(float least) {
        this.least = least;
    }

    @Override
    public void draw(Canvas c) {
        float w = getBounds().width(), h = getBounds().height();
        float tall = Math.min(h * 0.86f, w * 1.15f), wide = tall * 0.52f;
        if (tall < least) return;
        float x = getBounds().left + (w - wide) / 2, y = getBounds().top + (h - tall) / 2;
        float line = Math.max(2, tall * 0.008f);
        // the phone in the hand
        p.setStyle(Paint.Style.STROKE);
        p.setStrokeWidth(line);
        p.setColor(0x73FFFFFF);
        round(c, x, y, wide, tall, wide * 0.15f);
        // the new one
        float iw = wide * 0.72f, ih = tall * 0.76f, ix = x + (wide - iw) / 2, iy = y + (tall - ih) / 2, r = iw * 0.14f;
        p.setStyle(Paint.Style.FILL);
        p.setColor(0x40000000);
        round(c, ix + line, iy + line * 4, iw, ih, r);
        p.setColor(0xFFFFFFFF);
        round(c, ix - line * 1.4f, iy - line * 1.4f, iw + line * 2.8f, ih + line * 2.8f, r + line * 1.4f);
        Wallpaper screen = new Wallpaper(r);
        screen.setBounds(Math.round(ix), Math.round(iy), Math.round(ix + iw), Math.round(iy + ih));
        screen.draw(c);
        float gap = iw * 0.09f;
        p.setColor(0xE6FFFFFF);
        round(c, ix + iw - gap - iw * 0.42f, iy + gap * 1.3f, iw * 0.42f, iw * 0.10f, iw * 0.03f);
        p.setColor(0x47FFFFFF);
        round(c, ix + gap, iy + gap * 1.3f + iw * 0.18f, iw - gap * 2, iw * 0.25f, iw * 0.07f);
        p.setColor(0xFF7BE0AE);
        c.drawCircle(ix + iw - gap * 2, iy + gap * 1.3f + iw * 0.255f, iw * 0.024f, p);
        p.setColor(0xF2FFFFFF);
        round(c, ix + iw - gap * 1.7f - iw * 0.46f, iy + gap * 1.3f + iw * 0.315f, iw * 0.46f, iw * 0.055f, iw * 0.02f);
        float cell = (iw - gap * 2) / 4, icon = cell * 0.72f, top = iy + gap * 1.3f + iw * 0.56f;
        for (int i = 0; i < APPS.length; i++) {
            p.setColor(APPS[i]);
            round(c, ix + gap + cell * (i % 4) + (cell - icon) / 2, top + cell * 1.12f * (i / 4), icon, icon, icon * 0.3f);
        }
    }

    private void round(Canvas c, float x, float y, float w, float h, float r) {
        c.drawRoundRect(new RectF(x, y, x + w, y + h), r, r, p);
    }

    @Override
    public void setAlpha(int alpha) {}

    @Override
    public void setColorFilter(ColorFilter f) {}

    @Override
    @SuppressWarnings("deprecation")
    public int getOpacity() {
        return PixelFormat.TRANSLUCENT;
    }
}
