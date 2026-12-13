"""Saved looks: finished edit renders the user chose to keep."""


def saved_look(job):
    return job['status'] == 'done' and bool(job.get('name'))
