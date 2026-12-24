package app.hatif.jadid;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;

/**
 * Looks every quarter of an hour whether the new phone is still locked and connected. Some devices end apps to save the
 * battery, and its calls and messages would then wait until the user opens it.
 */
public final class Keeper extends JobService {
    private static final int ID = 1;

    static void hire(Context c) {
        JobScheduler s = c.getSystemService(JobScheduler.class);
        if (s.getPendingJob(ID) == null) {
            s.schedule(new JobInfo.Builder(ID, new ComponentName(c, Keeper.class)).setPeriodic(15 * 60_000).setPersisted(true).build());
        }
    }

    @Override
    public boolean onStartJob(JobParameters p) {
        App.io.execute(() -> {
            Address.heal(this);
            jobFinished(p, false);
        });
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters p) {
        return false;
    }
}
