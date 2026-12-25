PyTorch is installed for the tool `python`, and only there: programs that play and predictors have numpy, because loading PyTorch takes seconds. So train at your desk, save the weights with `np.savez` in `/work/data`,
and compute the forecast with numpy in the predictor. At night, `python` also takes `card=true` for a graphics card: @CARD_MB@ MB of its memory, @CARD_S@ s for one program, @CARD_NIGHT@ s for the whole night (loading counts).
What goes over a limit is stopped from outside, and what it did not save is lost. The card can be taken by other work; then your program runs on the processor, half a core, and you are told. So write
`device = "cuda" if torch.cuda.is_available() else "cpu"`, stop by the clock and not after a number of steps, and save along the way.
