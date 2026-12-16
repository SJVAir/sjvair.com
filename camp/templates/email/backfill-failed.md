{% load sjvair %}## {{ job_label|md_escape }} failed

{{ job_label|md_escape }} has failed after {{ job.consecutive_failures }} consecutive stalled batches and stopped retrying.

* **State**: {{ job.state|md_escape }}
* **Cursor**: {{ job.cursor }}
* **Range**: {{ job.range_start }} - {{ job.range_end }}
* **Last error**: {{ job.last_error|md_escape }}

This job will not resume on its own. Check `{{ management_command }} status` for details, investigate the cause, and either fix the underlying issue and `{{ management_command }} start --force` a new run, or leave it as-is if no further action is needed.
