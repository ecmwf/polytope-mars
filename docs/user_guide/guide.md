# User Guide for Polytope Feature Extraction on ECMWF Data

## Introduction

Polytope is a service which enables users to download "features" from entire datacubes of earth system data. The best way to access this data is via [earthkit-data](https://earthkit-data.readthedocs.io/en/latest/guide/sources.html#polytope).

Follow the links below to see how to request different types of features.

## Feature Documentation

- [Time Series](timeseries.md)
- [Vertical Profile](vertical_profile.md)
- [Polygon](polygon.md)
- [Bounding Box](boundingbox.md)
- [Trajectory](trajectory.md)
- [Circle](circle.md)
- [Position](position.md)
- [Shapefile](shapefile.md)

## Streaming and Configuration

- [Streaming: how a request is extracted and encoded, `format`, errors and output changes](streaming.md)
- [Configuration reference: `encoders.*` and `limits.*`](configuration.md)
- [Developer guide to the streaming pipeline](../design/streaming.md)
