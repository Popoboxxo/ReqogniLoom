# Hand-written: help_text-only correction on Icd.embedding (N-1733 / #2537).
#
# The two sentences of the help text were concatenated without a space
# ("persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS"). Django
# tracks help_text as part of the field state, so the model fix needs this
# AlterField to keep ``makemigrations --check`` clean. No database schema
# change is implied.

import pgvector.django.vector
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("icd", "0016_alter_icd_interface_type"),
    ]

    operations = [
        migrations.AlterField(
            model_name="icd",
            name="embedding",
            field=pgvector.django.vector.VectorField(
                blank=True,
                dimensions=384,
                help_text=(
                    "REQ-L2-VS-004: Semantic embedding for cosine similarity "
                    "search, sized by persistence.embedding_dimensions. "
                    "EMBEDDING_VECTOR_DIMENSIONS (#794). This row is mutable, "
                    "so the embedding is re-generated on every contract change "
                    "and a failed generation can be retried. Best-effort: NULL "
                    "when no embedding provider is configured."
                ),
                null=True,
            ),
        ),
    ]
