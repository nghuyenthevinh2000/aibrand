"""Default CLI entrypoint for loop.viral_analyzer (routes to profile_research)."""

from loop.viral_analyzer.profile_research.pipeline import main

if __name__ == "__main__":
    main()
