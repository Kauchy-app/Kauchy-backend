from django.db import migrations
from django.db.models import Count


def recount(apps, schema_editor):
    """Counters never went up on create (see PostLike.save); rebuild them from the rows."""
    PostModel = apps.get_model('kauch', 'PostModel')
    KauchModel = apps.get_model('kauch', 'KauchModel')
    for post in PostModel.objects.annotate(
        n_likes=Count('likes', distinct=True),
        n_comments=Count('comments', distinct=True),
        n_bookmarks=Count('bookmarks', distinct=True),
    ):
        PostModel.objects.filter(pk=post.pk).update(
            likes_count=post.n_likes, comments_count=post.n_comments, bookmarks_count=post.n_bookmarks,
        )
    for kauch in KauchModel.objects.annotate(n=Count('followers', distinct=True)):
        KauchModel.objects.filter(pk=kauch.pk).update(followers_count=kauch.n)


class Migration(migrations.Migration):
    dependencies = [('kauch', '0001_initial')]
    operations = [migrations.RunPython(recount, migrations.RunPython.noop)]
