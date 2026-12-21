"""Default CLI entrypoint for loop.viral_analyzer (routes to content_48h_research)."""

from loop.viral_analyzer.research.content_48h.pipeline import main

if __name__ == "__main__":
    main()
