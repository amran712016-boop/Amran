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
    private static final float[] SKY_AT = {0, 0.40f, 0.65f, 0.84f}, SKY_OF_A_CARD = {0, 0.45f, 0.77f, 1};
    private final Paint sky = new Paint(Paint.DITHER_FLAG), glow = new Paint(Paint.DITHER_FLAG), veil = new Paint(Paint.DITHER_FLAG);
    private final Paint sun = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint[] dune = {new Paint(Paint.ANTI_ALIAS_FLAG), new Paint(Paint.ANTI_ALIAS_FLAG), new Paint(Paint.ANTI_ALIAS_FLAG)};
    private final Path[] shape = {new Path(), new Path(), new Path()};
    private final float corner;
    private boolean wide;
    private float up;

    Wallpaper(float corner) {
        this.corner = corner;
        sun.setColor(0xFFE6A56E);
        dune[0].setColor(0xFF6E5B5C);
        dune[1].setColor(0xFF34495A);
        dune[2].setColor(0xFF14293B);
    }

    @Override
    protected void onBoundsChange(Rect b) {
        float w = b.width(), h = b.height(), x = b.left, y = b.top;
        // A card, which is wider than high, is full of text: only its lower edge is bright, and there is no sun. On a
        // screen the dock is at the bottom, so the horizon is higher.
        wide = w > h;
        up = wide ? -0.115f : 0.075f;
        sky.setShader(new LinearGradient(0, y, 0, y + (wide ? h * 1.1f : h), SKY, wide ? SKY_OF_A_CARD : SKY_AT, Shader.TileMode.CLAMP));
        glow.setShader(new RadialGradient(x + w * 0.27f, y + h * (wide ? 1.02f : 0.83f - up), Math.max(1, wide ? h * 0.9f : w * 0.75f),
                wide ? 0x8CF2B27A : 0x66F2B27A, 0x00F2B27A, Shader.TileMode.CLAMP));
        veil.setShader(new LinearGradient(0, y + h * 0.4f, 0, y + h * 0.85f, 0x00102436, 0x40102436, Shader.TileMode.CLAMP));
        curve(shape[0], b, 0.835f - up, 0.862f - up, 0.815f - up, 0.850f - up);
        curve(shape[1], b, 0.892f - up, 0.842f - up, 0.905f - up, 0.868f - up);
        float low = wide ? up : up / 2;
        curve(shape[2], b, 0.900f - low, 0.945f - low, 0.885f - low, 0.925f - low);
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
        if (!wide) c.drawCircle(b.left + b.width() * 0.27f, b.top + b.height() * (0.842f - up), b.width() * 0.06f, sun);
        c.drawRect(b, glow);
        for (int i = 0; i < shape.length; i++) c.drawPath(shape[i], dune[i]);
        if (wide) c.drawRect(b, veil);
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
