from django.db import migrations
from django.db.models import Count


def recount(apps, schema_editor):
    """Product likes never went up on create; rebuild likes_count from the rows."""
    Product = apps.get_model('Products_app', 'Product')
    for product in Product.objects.annotate(n=Count('product_likes', distinct=True)):
        Product.objects.filter(pk=product.pk).update(likes_count=product.n)


class Migration(migrations.Migration):
    dependencies = [('Products_app', '0004_product_sale_price')]
    operations = [migrations.RunPython(recount, migrations.RunPython.noop)]
