"""Default CLI entrypoint for loop.viral_analyzer (routes to content_48h_research)."""

from loop.viral_analyzer.content_48h_research.pipeline import main

if __name__ == "__main__":
    main()
