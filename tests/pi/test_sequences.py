"""pi/sequences/*.esq: the 12 installed sequences (I3).

The files are data for two consumers: Ekos (one job each, gain 260 / offset 10, the
``/%t/%T/%t_%T_%e_%D`` placeholder so exposure and date-time land in the frame name) and the app
(``read_esq_jobs``/``esq_durations`` for the picker and the travel check). The I3 bug was three
calibration files with no target and a placeholder without exposure, so they all wrote one
``ekos/Dark/_Dark_NNN.fits`` series; the target+type+exposure key below is what keeps the series
apart. Every Light sequence must also stay under the 60-minute field rule.
"""
from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from tests.pi import support

import adp_ekos  # noqa: E402  (support.py puts pi/ on sys.path)

SEQUENCES_DIR = support.PI_DIR / "sequences"

SAVE_DIR = "/Volumes/DragonSSD/Astrophotography/ekos"
PLACEHOLDER = "/%t/%T/%t_%T_%e_%D"
GAIN = "260"
OFFSET = "10"
MAX_LIGHT_MINUTES = 60.0

# file -> (target, type, exposure_s, count): the consumer-visible contract of each sequence.
EXPECTED = {
    "bb-30s.esq": ("broadband", "Light", 30.0, 90),
    "bright-hdr-10s.esq": ("bright-hdr", "Light", 10.0, 150),
    "bright-hdr-2s.esq": ("bright-hdr", "Light", 2.0, 60),
    "cal-darkflats.esq": ("darkflats", "Dark", 30.0, 30),
    "cal-darks-30s.esq": ("darks-30s", "Dark", 30.0, 30),
    "cal-darks-60s.esq": ("darks-60s", "Dark", 60.0, 30),
    "cal-flats-sv220.esq": ("flat-sv220", "Flat", 1.0, 30),
    "cal-flats-uvir.esq": ("flat-uvir", "Flat", 1.0, 30),
    "nb-30s.esq": ("nebula", "Light", 30.0, 90),
    "nb-60s.esq": ("nebula", "Light", 60.0, 45),
    "template.esq": ("bench", "Light", 1.0, 3),
    "test-5s.esq": ("test", "Light", 5.0, 10),
}


class SequenceFileTests(unittest.TestCase):
    def files(self):
        return sorted(path for path in SEQUENCES_DIR.glob("*.esq"))

    def job(self, path):
        root = ET.parse(str(path)).getroot()
        self.assertEqual(root.tag, "SequenceQueue", path.name)
        jobs = root.findall("Job")
        self.assertEqual(len(jobs), 1, f"{path.name}: exactly one job")
        return jobs[0]

    def text(self, job, tag, path):
        element = job.find(tag)
        self.assertIsNotNone(element, f"{path.name}: no <{tag}> element")
        return (element.text or "").strip()

    def test_the_twelve_expected_files(self):
        self.assertEqual([path.name for path in self.files()], sorted(EXPECTED))

    def test_every_file_is_ready_for_ekos(self):
        for path in self.files():
            with self.subTest(path=path.name):
                job = self.job(path)
                target, type_, exposure, count = EXPECTED[path.name]
                self.assertEqual(self.text(job, "TargetName", path), target)
                self.assertTrue(self.text(job, "TargetName", path), "target names the capture folder")
                self.assertEqual(self.text(job, "Type", path), type_)
                self.assertEqual(float(self.text(job, "Exposure", path)), exposure)
                self.assertEqual(int(self.text(job, "Count", path)), count)
                self.assertEqual(self.text(job, "FITSDirectory", path), SAVE_DIR)
                self.assertEqual(self.text(job, "PlaceholderFormat", path), PLACEHOLDER)
                self.assertEqual(self.text(job, "PlaceholderSuffix", path), "3")
                properties = {element.get("name"): (element.text or "").strip()
                              for element in job.findall("Properties/PropertyVector/OneElement")}
                self.assertEqual(properties.get("Gain"), GAIN)
                self.assertEqual(properties.get("Offset"), OFFSET)

    def test_the_app_reads_every_file(self):
        # the picker (read_esq_jobs) and the travel check (esq_durations) consume these files
        for path in self.files():
            with self.subTest(path=path.name):
                jobs = adp_ekos.read_esq_jobs(path)
                self.assertEqual(len(jobs), 1, f"{path.name}: one job")
                self.assertEqual(jobs[0].get("target"), EXPECTED[path.name][0])
                self.assertEqual(jobs[0].get("type"), EXPECTED[path.name][1])
                self.assertEqual(jobs[0].get("directory"), SAVE_DIR)
                durations = adp_ekos.esq_durations(path)
                self.assertIsNotNone(durations)
                self.assertGreater(durations[0], 0.0)

    def test_no_two_files_share_a_capture_series(self):
        # the new placeholder writes target/type/exposure/date into the name: two files with the
        # same target+type+exposure could interleave their _NNN counters in one folder
        seen = {}
        for path in self.files():
            job = self.job(path)
            key = (self.text(job, "TargetName", path), self.text(job, "Type", path),
                   self.text(job, "Exposure", path))
            self.assertNotIn(key, seen,
                             f"{path.name} shares its target/type/exposure with {seen.get(key)}")
            seen[key] = path.name

    def test_light_sequences_fit_the_60_minute_rule(self):
        for path in self.files():
            job = self.job(path)
            if self.text(job, "Type", path) != "Light":
                continue
            with self.subTest(path=path.name):
                seconds = adp_ekos.sequence_seconds(float(self.text(job, "Exposure", path)),
                                                    int(self.text(job, "Count", path)))
                minutes = seconds / 60.0
                self.assertLess(minutes, MAX_LIGHT_MINUTES,
                                f"{path.name}: about {minutes:.1f} min")


if __name__ == "__main__":
    unittest.main()
