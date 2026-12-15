"""Run with .sense/bin/python on the GPU host."""
import unittest
import numpy as np
import music

class MusicTest(unittest.TestCase):
    def test_pitch(self):
        t=np.arange(4*44100)/44100
        wave=(.22*np.sin(2*np.pi*440*t)+.1*np.sin(2*np.pi*880*t)).astype("f")
        hz,peak,provider=music.melody(wave)
        self.assertEqual(provider,"CUDAExecutionProvider")
        self.assertLess(abs(np.median(hz)-440),2)
        notes=music.notes(hz,peak,10,4)
        self.assertEqual(notes[0]["note"],"A4")
        self.assertTrue(10<=notes[0]["t"]<notes[0]["end"]<=14)
    def test_pulse(self):
        x=np.zeros(44100*6,dtype="f")
        self.assertEqual(music.beats(x,0),(None,[]))
        for k in range(11):
            i=int(44100*(.25+k*.5))
            x[i:i+2205]=np.sin(np.arange(2205)*.025)*np.exp(-np.arange(2205)/500)
        bpm,times=music.beats(x,10)
        self.assertEqual(bpm,120)
        np.testing.assert_allclose(times,10.25+np.arange(11)*.5,atol=.035)

