import typer

app = typer.Typer(
    name="relay",
    help="Maintain project context and generate AI handoffs.",
    no_args_is_help=True,
)


@app.command()
def version():
    """Show the Relay version."""
    typer.echo("Relay v0.1.0")


@app.command()
def hello():
    """Verify that Relay is working."""
    typer.echo("Relay is alive.")
    typer.echo("Project continuity starts here.")


if __name__ == "__main__":
    app()