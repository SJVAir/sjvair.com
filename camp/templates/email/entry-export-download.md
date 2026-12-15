{% load sjvair %}## Your data export is ready

Your data export for **{{ monitor.name|md_escape }}** is ready to download.

* **Monitor**: [{{ monitor.name|md_escape }}]({{ monitor.get_absolute_url|urlify }}) ({{ monitor.get_device|md_escape }})
* **Date range**: {{ start_date }} - {{ end_date }}
* **Download**: [{{ url }}]({{ url }})

Thanks!

The [SJVAir.com](https://www.sjvair.com/) team
