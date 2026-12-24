package app.hatif.jadid;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.RadialGradient;
import android.graphics.Rect;
import android.graphics.Shader;
import android.graphics.drawable.Drawable;

/** The new phone's wallpaper: first light over dunes. Drawn, so that it is sharp on any screen and weighs nothing. */
final class Wallpaper extends Drawable {
    private static final int[] SKY = {0xFF0F2336, 0xFF1C4059, 0xFF3D6B80, 0xFFB47A5C};
    private static final float[] SKY_AT = {0, 0.40f, 0.65f, 0.84f};
    private final Paint sky = new Paint(Paint.DITHER_FLAG), glow = new Paint(Paint.DITHER_FLAG), sun = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint[] dune = {new Paint(Paint.ANTI_ALIAS_FLAG), new Paint(Paint.ANTI_ALIAS_FLAG), new Paint(Paint.ANTI_ALIAS_FLAG)};
    private final Path[] shape = {new Path(), new Path(), new Path()};
    private final float corner;
    private boolean wide;
    private float up;

    Wallpaper(float corner) {
        this.corner = corner;
        sun.setColor(0xFFF3C592);
        dune[0].setColor(0xFF6E5B5C);
        dune[1].setColor(0xFF34495A);
        dune[2].setColor(0xFF14293B);
    }

    @Override
    protected void onBoundsChange(Rect b) {
        float w = b.width(), h = b.height(), x = b.left, y = b.top;
        sky.setShader(new LinearGradient(0, y, 0, y + h, SKY, SKY_AT, Shader.TileMode.CLAMP));
        // On a card, which is wider than high, there is text where the sun would be. On a screen the dock is at the
        // bottom, so the horizon is higher.
        wide = w > h;
        up = wide ? 0 : 0.075f;
        glow.setShader(new RadialGradient(x + w * 0.27f, y + h * (0.83f - up), Math.max(1, wide ? h * 0.9f : w * 0.75f), 0x66F2B27A, 0x00F2B27A, Shader.TileMode.CLAMP));
        curve(shape[0], b, 0.835f - up, 0.862f - up, 0.815f - up, 0.850f - up);
        curve(shape[1], b, 0.892f - up, 0.842f - up, 0.905f - up, 0.868f - up);
        curve(shape[2], b, 0.900f - up / 2, 0.945f - up / 2, 0.885f - up / 2, 0.925f - up / 2);
    }

    private static void curve(Path p, Rect b, float start, float dip, float rise, float end) {
        float w = b.width(), h = b.height(), x = b.left, y = b.top;
        p.rewind();
        p.moveTo(x, y + h * start);
        p.cubicTo(x + w * 0.35f, y + h * dip, x + w * 0.6f, y + h * rise, x + w, y + h * end);
        p.lineTo(x + w, y + h);
        p.lineTo(x, y + h);
        p.close();
    }

    @Override
    public void draw(Canvas c) {
        Rect b = getBounds();
        int save = c.save();
        if (corner > 0) {
            Path clip = new Path();
            clip.addRoundRect(b.left, b.top, b.right, b.bottom, corner, corner, Path.Direction.CW);
            c.clipPath(clip);
        }
        c.drawRect(b, sky);
        if (!wide) c.drawCircle(b.left + b.width() * 0.27f, b.top + b.height() * (0.822f - up), b.width() * 0.075f, sun);
        c.drawRect(b, glow);
        for (int i = 0; i < shape.length; i++) c.drawPath(shape[i], dune[i]);
        c.restoreToCount(save);
    }

    @Override
    public void setAlpha(int alpha) {}

    @Override
    public void setColorFilter(ColorFilter f) {}

    @Override
    @SuppressWarnings("deprecation")
    public int getOpacity() {
        return corner > 0 ? PixelFormat.TRANSLUCENT : PixelFormat.OPAQUE;
    }
}
