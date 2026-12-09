# Merging projects and experiments

Two people logging to one project name each get a project of their own when neither can write to the other's.
Merging puts them back together.

## Merging a project

**Open the project, click the merge icon beside its name, and pick the project to merge it into.**
You must own both projects; an admin owns every project.

- Every experiment moves into the target, its trashed ones included.
- An experiment with the same name as one of the target's live experiments is merged into it, as below.
- Each member of the merged project keeps at least their role on the target, and so do pending invites and the role everyone has.
- Run tags move over; a tag the target has a tag of the same name for is folded into it.
- Comparisons move over.
- The merged project's own plugin settings (its retention rule, say) are dropped: the target's stand.
- The merged project is then deleted for good, not moved to the Trash.

## Merging an experiment

**Open the experiment, click the merge icon beside its name, and pick another experiment of its project.**
You need the editor role on the project, or the `experiment:delete` scope.

- Every run moves into the target, trashed ones included, with everything logged to it: metrics, histograms, hyperparameters, artifacts, tags and pins.
- Its notes and saved views move over.
- Its shared layout and plugin settings are dropped: the target's stand.
- The merged experiment is then deleted for good.

An experiment with a run still running isn't merged: the run's client names the experiment it started in, so its next batch would be refused.
Merge it once its runs have ended, or been given up as lost.
A project merge refuses only for a running run in an experiment it would merge; one that only moves keeps logging.

## What to know first

A merge can't be undone, and it's recorded in the admin page's audit log.

A merge happens in one transaction, which rewrites every row logged to what it merges.
For an experiment with millions of logged steps, that holds the database for a while: on SQLite, every other write waits for it.

To stop duplicate projects being made at all, set `DLBOARD_NEW_PROJECT_ACCESS=editor` (see [configuration](configuration.md)).
Everyone signed in can then write to a new project, so a second person logging to its name writes to it.
