{% load sjvair %}## New message from the contact form

* **Name**: {{ name|md_escape }}
* **Email**: {{ email|md_escape }}
* **Topic**: {{ topic|md_escape }}
* **Timestamp**: {% now "SHORT_DATETIME_FORMAT" %}

---

{{ message|md_escape }}
