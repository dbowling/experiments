"""`hello`: print a greeting.

The CLI itself doesn't matter. It stands in for any Python application the
pipeline builds into a multi-arch image.
"""

import platform

import click


@click.command()
@click.option("--name", default="world", show_default=True, help="Who to greet.")
@click.option("--verbose", is_flag=True, help="Also print the Python version and CPU architecture.")
@click.version_option(package_name="gha-ci-hello")
def main(name: str, verbose: bool) -> None:
    """Print a greeting."""
    click.echo(f"hello {name}")
    if verbose:
        click.echo(f"python {platform.python_version()} on {platform.machine()}")
