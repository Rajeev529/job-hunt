from django import template
register = template.Library()


@register.filter
def get(d, k):
    try:
        return d.get(k, "")
    except AttributeError:
        return ""
